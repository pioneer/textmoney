//! TextMoney's accounting engine: a Python binding over pinned, unmodified upstream Ledgermill.
//!
//! Two passes run on the same in-memory files, one after the other on one thread with a 64 MiB
//! stack, without the GIL:
//!
//! * `ledgermill::load` gives the booked accounting view: transactions, flat postings, prices
//!   and findings (Ledgermill's public API).
//! * A syntax pass with the parser Ledgermill itself depends on gives what that public API
//!   leaves out and TextMoney needs: byte spans of every directive and posting, metadata, tags,
//!   links, and the non-transaction directives (`open`, `close`, `custom`, ...).
//!
//! Transaction rows (`rows.rs`) are built from the syntax pass, except that an amount a journal
//! leaves out is taken from the booked view of the same text. The rows also carry the
//! transactions Ledgermill adds for `pad` directives.
//!
//! Numbers cross the boundary as decimal strings and are never floats. Spans are UTF-8 byte
//! offsets into the text as given; the Python side converts or slices bytes.

use std::thread;

/// Stack of the thread that runs every pass, in bytes. Both passes recurse on expression depth,
/// so none of them runs on the caller's thread, whose stack size is not ours to choose.
const PASS_STACK: usize = 64 << 20;

/// Longest line either pass is given, in bytes. An expression sits on one line and the parser
/// recurses on its depth (about 220 bytes of stack per term of a flat chain), so this bounds the
/// stack use: with `PASS_STACK` the parser was measured safe up to about 600 KB of `1+1+...`
/// and the limit leaves more than a factor of two. Longer lines are refused, never parsed.
const MAX_LINE: usize = 256 << 10;

/// The first line over `MAX_LINE`: its 1-based number and length.
fn oversized_line(text: &str) -> Option<(usize, usize)> {
    text.split('\n')
        .enumerate()
        .find(|(_, line)| line.len() > MAX_LINE)
        .map(|(index, line)| (index + 1, line.len()))
}

fn oversized_reason((line, length): (usize, usize)) -> String {
    format!("refused: line {line} has {length} bytes; lines over {MAX_LINE} bytes are refused")
}

/// Run `work` on a thread with a `PASS_STACK` stack and wait for it. Both the engine pass and the
/// syntax pass recurse on expression depth; the stack of whichever thread called `load` (a 1 MiB
/// worker thread, say) must not decide whether a long expression ends the process.
fn on_pass_stack<T: Send>(work: impl FnOnce() -> T + Send) -> PyResult<T> {
    thread::scope(|scope| {
        thread::Builder::new()
            .stack_size(PASS_STACK)
            .spawn_scoped(scope, work)
            .map_err(|error| PyValueError::new_err(format!("no thread for the passes: {error}")))?
            .join()
            .map_err(|_| PyValueError::new_err("a pass panicked"))
    })
}

/// The name Ledgermill is given for file `index`. Its extension decides which rules apply:
/// `.beancount` and `.bean` get Beancount's, anything else goes through a laxer parser that skips
/// the account, currency and balance checks. TextMoney journals are Beancount whatever they are
/// called, so every file is passed under a `.beancount` name and the real name stays ours.
fn engine_name(index: usize) -> String {
    format!("file-{index}.beancount")
}

/// The real name behind a name from `engine_name`; anything else is returned unchanged.
fn real_name<'a>(names: &'a [String], engine: &'a str) -> &'a str {
    engine
        .strip_prefix("file-")
        .and_then(|rest| rest.strip_suffix(".beancount"))
        .and_then(|index| index.parse::<usize>().ok())
        .and_then(|index| names.get(index))
        .map_or(engine, String::as_str)
}
use std::time::Instant;

mod rows;

use beancount_parser_lima as lima;
use lima::Report as _;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyTuple};

const LEDGERMILL_VERSION: &str = "0.3.0";
const PARSER_VERSION: &str = "0.16.4";

/// A metadata or custom value: its Beancount type and its text.
type Value = (&'static str, String);

struct SyntaxIssue {
    message: String,
    start: usize,
    end: usize,
}

struct PostingSyntax {
    start: usize,
    end: usize,
    flag: Option<String>,
    account: String,
    number: Option<String>,
    currency: Option<String>,
    cost: Option<String>,
    price: Option<(&'static str, Option<String>, Option<String>)>,
    meta: Vec<(String, Value)>,
}

struct DirectiveSyntax {
    kind: &'static str,
    date: String,
    start: usize,
    end: usize,
    meta: Vec<(String, Value)>,
    tags: Vec<String>,
    links: Vec<String>,
    fields: Vec<(&'static str, Field)>,
    postings: Vec<PostingSyntax>,
}

enum Field {
    Text(String),
    Texts(Vec<String>),
    Values(Vec<Value>),
    Missing,
}

#[derive(Default)]
struct FileSyntax {
    ok: bool,
    errors: Vec<SyntaxIssue>,
    directives: Vec<DirectiveSyntax>,
    title: Option<String>,
    operating_currencies: Vec<String>,
    plugins: Vec<(String, Option<String>)>,
    line_starts: Vec<usize>,
}

fn line_starts(text: &str) -> Vec<usize> {
    let mut starts = vec![0];
    starts.extend(
        text.bytes()
            .enumerate()
            .filter(|&(_, byte)| byte == b'\n')
            .map(|(at, _)| at + 1),
    );
    starts
}

fn line_of(starts: &[usize], offset: usize) -> usize {
    match starts.binary_search(&offset) {
        Ok(index) => index + 1,
        Err(index) => index,
    }
}

/// A number as exact text. A literal is its decimal as written; an arithmetic expression is
/// `=` followed by a fully parenthesised infix form of its literals, for Python to evaluate in
/// Beancount's decimal context: the parser's own result rounds to the operands' places, so
/// `(10 / 3)` would read as `3` where Beancount reads `3.333333333333333333333333333`.
fn number_text(value: &lima::ExprValue) -> String {
    fn infix(expr: &lima::Expr, out: &mut String) {
        let binary = |left: &lima::Expr, op: &str, right: &lima::Expr, out: &mut String| {
            out.push_str("( ");
            infix(left, out);
            out.push(' ');
            out.push_str(op);
            out.push(' ');
            infix(right, out);
            out.push_str(" )");
        };
        match expr {
            lima::Expr::Value(value) => out.push_str(&value.to_string()),
            lima::Expr::Add(left, right) => binary(left, "+", right, out),
            lima::Expr::Sub(left, right) => binary(left, "-", right, out),
            lima::Expr::Mul(left, right) => binary(left, "*", right, out),
            lima::Expr::Div(left, right) => binary(left, "/", right, out),
            lima::Expr::Neg(inner) => {
                out.push_str("( - ");
                infix(inner, out);
                out.push_str(" )");
            }
            lima::Expr::Paren(inner) => infix(inner, out),
        }
    }
    match value.expr() {
        lima::Expr::Value(value) => value.to_string(),
        expr => {
            let mut out = String::from("=");
            infix(expr, &mut out);
            out
        }
    }
}

fn flag_text(flag: &lima::Flag) -> String {
    flag.to_string()
}

fn meta_value(value: &lima::MetaValue<'_>) -> Value {
    match value {
        lima::MetaValue::Simple(simple) => match simple {
            lima::SimpleValue::String(text) => ("string", (*text).to_owned()),
            lima::SimpleValue::Currency(currency) => ("currency", currency.to_string()),
            lima::SimpleValue::Account(account) => ("account", account.to_string()),
            lima::SimpleValue::Tag(tag) => ("tag", tag.to_string()),
            lima::SimpleValue::Link(link) => ("link", link.to_string()),
            lima::SimpleValue::Date(date) => ("date", date.to_string()),
            lima::SimpleValue::Bool(flag) => ("bool", if *flag { "TRUE" } else { "FALSE" }.into()),
            lima::SimpleValue::Null => ("null", String::new()),
            lima::SimpleValue::Expr(expr) => ("number", number_text(expr)),
        },
        lima::MetaValue::Amount(amount) => (
            "amount",
            format!(
                "{} {}",
                number_text(amount.number().item()),
                amount.currency().item()
            ),
        ),
    }
}

/// Python's `date` starts at year 1; the parser also reads year 0.
fn unsupported_date(text: &str) -> bool {
    text.starts_with("0000-") || text.starts_with('-')
}

/// Values the parser reads but TextMoney does not: a link is not a Beancount value, a date before
/// year 1 cannot be held, and a `custom` value is never a currency, a tag or empty. Each is a
/// syntax error at the value.
fn refuse_value(
    value: &lima::MetaValue<'_>,
    custom: bool,
    start: usize,
    end: usize,
    issues: &mut Vec<SyntaxIssue>,
) {
    use lima::SimpleValue as S;
    let message = match value {
        lima::MetaValue::Simple(S::Link(_)) => "a link is not a valid value",
        lima::MetaValue::Simple(S::Date(date)) if unsupported_date(&date.to_string()) => {
            "unsupported date"
        }
        lima::MetaValue::Simple(S::Currency(_) | S::Tag(_) | S::Null) if custom => {
            "not a valid custom value"
        }
        _ => return,
    };
    issues.push(SyntaxIssue {
        message: message.to_owned(),
        start,
        end,
    });
}

/// Beancount has tags and links on transactions, notes and documents only; the parser reads them
/// on every directive.
fn refuse_tags(meta: &lima::Metadata<'_>, kind: &str, issues: &mut Vec<SyntaxIssue>) {
    if matches!(kind, "transaction" | "note" | "document") {
        return;
    }
    let spans = meta
        .tags()
        .map(|tag| tag.span())
        .chain(meta.links().map(|link| link.span()));
    if let Some(span) = spans.min_by_key(|span| span.start) {
        issues.push(SyntaxIssue {
            message: "tags and links are not allowed here".to_owned(),
            start: span.start,
            end: span.end,
        });
    }
}

/// Metadata, tags and links in source order. The parser keeps them in hash sets, whose order
/// changes from run to run, so they are sorted by position; tags and links lose their `#`/`^`.
fn metadata(
    meta: &lima::Metadata<'_>,
    issues: &mut Vec<SyntaxIssue>,
) -> (Vec<(String, Value)>, Vec<String>, Vec<String>) {
    let mut pairs: Vec<_> = meta
        .key_values()
        .map(|(key, value)| {
            let span = value.span();
            refuse_value(value.item(), false, span.start, span.end, issues);
            (
                key.span().start,
                key.item().to_string(),
                meta_value(value.item()),
            )
        })
        .collect();
    pairs.sort_by_key(|(start, _, _)| *start);
    let mut tags: Vec<_> = meta
        .tags()
        .map(|tag| (tag.span().start, tag.item().as_ref().to_owned()))
        .collect();
    tags.sort();
    let mut links: Vec<_> = meta
        .links()
        .map(|link| (link.span().start, link.item().as_ref().to_owned()))
        .collect();
    links.sort();
    (
        pairs
            .into_iter()
            .map(|(_, key, value)| (key, value))
            .collect(),
        tags.into_iter().map(|(_, tag)| tag).collect(),
        links.into_iter().map(|(_, link)| link).collect(),
    )
}

fn scoped(value: &lima::ScopedExprValue) -> (&'static str, String) {
    match value {
        lima::ScopedExprValue::PerUnit(value) => ("unit", number_text(value)),
        lima::ScopedExprValue::Total(value) => ("total", number_text(value)),
    }
}

fn posting_syntax(
    text: &str,
    posting: &lima::Spanned<lima::Posting<'_>>,
    issues: &mut Vec<SyntaxIssue>,
) -> PostingSyntax {
    let span = posting.span();
    let price = posting.price_annotation().map(|price| match price.item() {
        lima::PriceSpec::Unspecified => ("unit", None, None),
        lima::PriceSpec::BareCurrency(currency) => ("unit", None, Some(currency.to_string())),
        lima::PriceSpec::BareAmount(value) => {
            let (kind, number) = scoped(value);
            (kind, Some(number), None)
        }
        lima::PriceSpec::CurrencyAmount(value, currency) => {
            let (kind, number) = scoped(value);
            (kind, Some(number), Some(currency.to_string()))
        }
    });
    let (meta, _, _) = metadata(posting.metadata(), issues);
    PostingSyntax {
        start: span.start,
        end: span.end,
        flag: posting.flag().map(|flag| flag_text(flag.item())),
        account: posting.account().item().to_string(),
        number: posting.amount().map(|amount| number_text(amount.item())),
        currency: posting
            .currency()
            .map(|currency| currency.item().to_string()),
        cost: posting.cost_spec().map(|cost| {
            let span = cost.span();
            text.get(span.start..span.end)
                .unwrap_or_default()
                .to_owned()
        }),
        price,
        meta,
    }
}

fn directive_syntax(
    text: &str,
    directive: &lima::Spanned<lima::Directive<'_>>,
    issues: &mut Vec<SyntaxIssue>,
) -> DirectiveSyntax {
    use lima::DirectiveVariant as V;
    let span = directive.span();
    if unsupported_date(&directive.date().item().to_string()) {
        issues.push(SyntaxIssue {
            message: "unsupported date".to_owned(),
            start: span.start,
            end: span.end,
        });
    }
    let (meta, tags, links) = metadata(directive.metadata(), issues);
    let mut fields: Vec<(&'static str, Field)> = Vec::new();
    let mut postings = Vec::new();
    let text_of = |value: &str| Field::Text(value.to_owned());
    let kind = match directive.variant() {
        V::Transaction(transaction) => {
            fields.push(("flag", Field::Text(flag_text(transaction.flag().item()))));
            fields.push((
                "payee",
                transaction
                    .payee()
                    .map_or(Field::Missing, |payee| text_of(payee.item())),
            ));
            fields.push((
                "narration",
                transaction
                    .narration()
                    .map_or(Field::Missing, |narration| text_of(narration.item())),
            ));
            postings = transaction
                .postings()
                .map(|posting| posting_syntax(text, posting, issues))
                .collect();
            "transaction"
        }
        V::Price(price) => {
            fields.push(("currency", Field::Text(price.currency().item().to_string())));
            let amount = price.amount().item();
            fields.push(("number", Field::Text(number_text(amount.number().item()))));
            fields.push(("quote", Field::Text(amount.currency().item().to_string())));
            "price"
        }
        V::Balance(balance) => {
            fields.push(("account", Field::Text(balance.account().item().to_string())));
            let atol = balance.atol().item();
            fields.push((
                "number",
                Field::Text(number_text(atol.amount().number().item())),
            ));
            fields.push((
                "currency",
                Field::Text(atol.amount().currency().item().to_string()),
            ));
            fields.push((
                "tolerance",
                atol.tolerance().map_or(Field::Missing, |tolerance| {
                    Field::Text(tolerance.item().to_string())
                }),
            ));
            "balance"
        }
        V::Open(open) => {
            fields.push(("account", Field::Text(open.account().item().to_string())));
            fields.push((
                "currencies",
                Field::Texts(open.currencies().map(|c| c.item().to_string()).collect()),
            ));
            fields.push((
                "booking",
                open.booking().map_or(Field::Missing, |booking| {
                    Field::Text(booking.item().as_ref().to_owned())
                }),
            ));
            "open"
        }
        V::Close(close) => {
            fields.push(("account", Field::Text(close.account().item().to_string())));
            "close"
        }
        V::Commodity(commodity) => {
            fields.push((
                "currency",
                Field::Text(commodity.currency().item().to_string()),
            ));
            "commodity"
        }
        V::Pad(pad) => {
            fields.push(("account", Field::Text(pad.account().item().to_string())));
            fields.push(("source", Field::Text(pad.source().item().to_string())));
            "pad"
        }
        V::Document(document) => {
            fields.push((
                "account",
                Field::Text(document.account().item().to_string()),
            ));
            fields.push(("path", text_of(document.path().item())));
            "document"
        }
        V::Note(note) => {
            fields.push(("account", Field::Text(note.account().item().to_string())));
            fields.push(("comment", text_of(note.comment().item())));
            "note"
        }
        V::Event(event) => {
            fields.push(("type", text_of(event.event_type().item())));
            fields.push(("description", text_of(event.description().item())));
            "event"
        }
        V::Query(query) => {
            fields.push(("name", text_of(query.name().item())));
            fields.push(("query", text_of(query.content().item())));
            "query"
        }
        V::Custom(custom) => {
            fields.push(("type", text_of(custom.type_().item())));
            fields.push((
                "values",
                Field::Values(
                    custom
                        .values()
                        .map(|value| {
                            let span = value.span();
                            refuse_value(value.item(), true, span.start, span.end, issues);
                            meta_value(value.item())
                        })
                        .collect(),
                ),
            ));
            "custom"
        }
    };
    refuse_tags(directive.metadata(), kind, issues);
    DirectiveSyntax {
        kind,
        date: directive.date().item().to_string(),
        start: span.start,
        end: span.end,
        meta,
        tags,
        links,
        fields,
        postings,
    }
}

/// Byte order mark: the parser refuses it, so it is skipped and every span shifted past it.
const BOM: &str = "\u{feff}";

fn syntax_pass(full: &str) -> FileSyntax {
    let starts = line_starts(full);
    let (shift, text) = match full.strip_prefix(BOM) {
        Some(rest) => (BOM.len(), rest),
        None => (0, full),
    };
    // The parser panics on some inputs (`(1 / 0)` divides in rust_decimal). A panic must not
    // cross into Python or lose the file: it becomes a syntax error at the start of the file.
    let parsed = match oversized_line(text) {
        Some(found) => Err(oversized_reason(found)
            .trim_start_matches("refused: ")
            .to_owned()),
        None => std::panic::catch_unwind(|| parse_text(text, starts.clone())).map_err(|panic| {
            format!(
                "the parser stopped unexpectedly: {}",
                panic_reason(panic.as_ref())
            )
        }),
    };
    let mut syntax = match parsed {
        Ok(syntax) => syntax,
        Err(message) => FileSyntax {
            ok: false,
            errors: vec![SyntaxIssue {
                message,
                start: 0,
                end: 0,
            }],
            line_starts: starts,
            ..FileSyntax::default()
        },
    };
    if shift > 0 {
        shift_spans(&mut syntax, shift);
    }
    // The parser reports unbalanced `pushtag`/`pushmeta` in hash order, so the first error moved
    // between runs of the same input (found by fuzzing). Position order is stable.
    syntax.errors.sort_by_key(|issue| (issue.start, issue.end));
    syntax
}

fn shift_spans(syntax: &mut FileSyntax, shift: usize) {
    for error in &mut syntax.errors {
        error.start += shift;
        error.end += shift;
    }
    for directive in &mut syntax.directives {
        directive.start += shift;
        directive.end += shift;
        for posting in &mut directive.postings {
            posting.start += shift;
            posting.end += shift;
        }
    }
}

fn parse_text(text: &str, starts: Vec<usize>) -> FileSyntax {
    let sources = lima::BeancountSources::from(text);
    let parser = lima::BeancountParser::new(&sources);
    match parser.parse() {
        Ok(success) => {
            let mut issues = Vec::new();
            let directives = success
                .directives
                .iter()
                .map(|directive| directive_syntax(text, directive, &mut issues))
                .collect();
            FileSyntax {
                ok: issues.is_empty(),
                errors: issues,
                directives,
                title: success
                    .options
                    .title()
                    .map(|title| (*title.item()).to_owned()),
                operating_currencies: success
                    .options
                    .operating_currency()
                    .map(|currency| currency.to_string())
                    .collect(),
                plugins: success
                    .plugins
                    .iter()
                    .map(|plugin| {
                        (
                            (*plugin.module_name().item()).to_owned(),
                            plugin.config().map(|config| (*config.item()).to_owned()),
                        )
                    })
                    .collect(),
                line_starts: starts,
            }
        }
        Err(failure) => FileSyntax {
            ok: false,
            errors: failure
                .errors
                .iter()
                .map(|error| {
                    let span = error.span();
                    SyntaxIssue {
                        message: error.to_string(),
                        start: span.start,
                        end: span.end,
                    }
                })
                .collect(),
            line_starts: starts,
            ..FileSyntax::default()
        },
    }
}

/// The result of one load: Ledgermill's booked ledger plus the syntax pass of every file.
#[pyclass(frozen, module = "textmoney_engine._native")]
struct Loaded {
    ledger: ledgermill::Ledger,
    names: Vec<String>,
    syntax: Vec<FileSyntax>,
    /// Why Ledgermill stopped unexpectedly, if it panicked: then the ledger is empty and
    /// `findings()` starts with an `engine-panic` error, so nothing is shown as valid.
    panic: Option<String>,
    /// Ready transaction rows (`load(..., rows=True)`): a dict, or `None` when they were not
    /// requested or the syntax pass failed.
    rows: Option<Py<PyDict>>,
    /// The line of the input that was refused unread, or 0.
    refused_line: usize,
    /// Phase timings in milliseconds, in order.
    timings: Vec<(&'static str, f64)>,
}

fn panic_reason(panic: &(dyn std::any::Any + Send)) -> String {
    panic
        .downcast_ref::<&str>()
        .map(|text| (*text).to_owned())
        .or_else(|| panic.downcast_ref::<String>().cloned())
        .unwrap_or_else(|| "unknown".to_owned())
}

fn value_tuple<'py>(py: Python<'py>, value: &Value) -> PyResult<Bound<'py, PyTuple>> {
    PyTuple::new(py, [value.0, value.1.as_str()])
}

fn meta_dict<'py>(py: Python<'py>, meta: &[(String, Value)]) -> PyResult<Bound<'py, PyDict>> {
    let dict = PyDict::new(py);
    for (key, value) in meta {
        dict.set_item(key, value_tuple(py, value)?)?;
    }
    Ok(dict)
}

fn quantity<'py>(
    py: Python<'py>,
    quantity: &ledgermill::Quantity,
) -> PyResult<Bound<'py, PyTuple>> {
    PyTuple::new(
        py,
        [quantity.quantity.as_str(), quantity.commodity.as_str()],
    )
}

fn amount_dict<'py>(py: Python<'py>, amount: &ledgermill::Amount) -> PyResult<Bound<'py, PyDict>> {
    let dict = PyDict::new(py);
    dict.set_item("number", &amount.quantity)?;
    dict.set_item("currency", &amount.commodity)?;
    match &amount.cost {
        None => dict.set_item("price", py.None())?,
        Some(ledgermill::Cost::Unit { amount }) => {
            dict.set_item("price", ("unit", quantity(py, amount)?))?;
        }
        Some(ledgermill::Cost::Total { amount }) => {
            dict.set_item("price", ("total", quantity(py, amount)?))?;
        }
    }
    match &amount.lot {
        None => dict.set_item("lot", py.None())?,
        Some(lot) => {
            let cost = match &lot.cost {
                Some(cost) => quantity(py, cost)?.into_any(),
                None => py.None().into_bound(py),
            };
            dict.set_item("lot", (cost, lot.date.as_deref(), lot.label.as_deref()))?;
        }
    }
    Ok(dict)
}

/// One directive as the dict the Python side reads (`syntax()` and the rows' other kinds).
fn directive_item<'py>(
    py: Python<'py>,
    starts: &[usize],
    directive: &DirectiveSyntax,
) -> PyResult<Bound<'py, PyDict>> {
    let item = PyDict::new(py);
    item.set_item("kind", directive.kind)?;
    item.set_item("date", &directive.date)?;
    item.set_item("span", (directive.start, directive.end))?;
    item.set_item("line", line_of(starts, directive.start))?;
    item.set_item("meta", meta_dict(py, &directive.meta)?)?;
    item.set_item("tags", &directive.tags)?;
    item.set_item("links", &directive.links)?;
    for (key, field) in &directive.fields {
        match field {
            Field::Text(text) => item.set_item(*key, text)?,
            Field::Texts(texts) => item.set_item(*key, texts)?,
            Field::Values(values) => {
                let items = PyList::empty(py);
                for value in values {
                    items.append(value_tuple(py, value)?)?;
                }
                item.set_item(*key, items)?;
            }
            Field::Missing => item.set_item(*key, py.None())?,
        }
    }
    if directive.kind == "transaction" {
        let postings = PyList::empty(py);
        for posting in &directive.postings {
            let row = PyDict::new(py);
            row.set_item("span", (posting.start, posting.end))?;
            row.set_item("line", line_of(starts, posting.start))?;
            row.set_item("flag", posting.flag.as_deref())?;
            row.set_item("account", &posting.account)?;
            row.set_item("number", posting.number.as_deref())?;
            row.set_item("currency", posting.currency.as_deref())?;
            row.set_item("cost", posting.cost.as_deref())?;
            match &posting.price {
                None => row.set_item("price", py.None())?,
                Some((kind, number, currency)) => {
                    row.set_item("price", (*kind, number.as_deref(), currency.as_deref()))?
                }
            }
            row.set_item("meta", meta_dict(py, &posting.meta)?)?;
            postings.append(row)?;
        }
        item.set_item("postings", postings)?;
    }
    Ok(item)
}

#[pymethods]
impl Loaded {
    /// The file names, in the order given to `load`.
    #[getter]
    fn files(&self) -> Vec<String> {
        self.names.clone()
    }

    /// The ready rows, or `None` when they were not requested or the syntax pass failed.
    #[getter]
    fn rows<'py>(&self, py: Python<'py>) -> Option<Bound<'py, PyDict>> {
        self.rows.as_ref().map(|rows| rows.bind(py).clone())
    }

    /// Native phase timings in milliseconds: parse, rows and materialise.
    fn timings(&self) -> Vec<(String, f64)> {
        self.timings
            .iter()
            .map(|(name, millis)| ((*name).to_owned(), *millis))
            .collect()
    }

    /// Whether file `index` parsed, and its syntax errors as `(message, start, end, line)`;
    /// the cheap check (`syntax()` builds the whole tree).
    fn syntax_status(&self, index: usize) -> PyResult<(bool, Vec<(String, usize, usize, usize)>)> {
        let file = self
            .syntax
            .get(index)
            .ok_or_else(|| PyValueError::new_err(format!("no file at index {index}")))?;
        Ok((
            file.ok,
            file.errors
                .iter()
                .map(|error| {
                    (
                        error.message.clone(),
                        error.start,
                        error.end,
                        line_of(&file.line_starts, error.start),
                    )
                })
                .collect(),
        ))
    }

    /// `(kind, line, start)` of every directive of file `index`, for locating edits.
    fn spans(&self, index: usize) -> PyResult<Vec<(&'static str, usize, usize)>> {
        let file = self
            .syntax
            .get(index)
            .ok_or_else(|| PyValueError::new_err(format!("no file at index {index}")))?;
        Ok(file
            .directives
            .iter()
            .map(|directive| {
                (
                    directive.kind,
                    line_of(&file.line_starts, directive.start),
                    directive.start,
                )
            })
            .collect())
    }

    /// Ledgermill findings, in its order (bean-check order), each a dict.
    fn findings<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyList>> {
        let list = PyList::empty(py);
        if let Some(reason) = &self.panic {
            let dict = PyDict::new(py);
            let (code, message) = match reason.strip_prefix("refused: ") {
                Some(rest) => ("input-refused", rest.to_owned()),
                None => (
                    "engine-panic",
                    format!("Ledgermill stopped unexpectedly: {reason}"),
                ),
            };
            dict.set_item("code", code)?;
            dict.set_item("severity", "error")?;
            dict.set_item("file", self.names.first())?;
            dict.set_item("line", self.refused_line)?;
            dict.set_item("column", py.None())?;
            dict.set_item("message", message)?;
            dict.set_item("details", "{}")?;
            list.append(dict)?;
        }
        for finding in self.ledger.check() {
            let dict = PyDict::new(py);
            dict.set_item("code", &finding.code)?;
            dict.set_item(
                "severity",
                match finding.severity {
                    ledgermill::Severity::Error => "error",
                    ledgermill::Severity::Warning => "warning",
                },
            )?;
            dict.set_item("file", real_name(&self.names, &finding.file))?;
            dict.set_item("line", finding.line)?;
            dict.set_item("column", finding.column)?;
            dict.set_item("message", &finding.message)?;
            dict.set_item("details", finding.details.to_string())?;
            list.append(dict)?;
        }
        Ok(list)
    }

    /// Booked transactions in Ledgermill's order (date, then source order).
    fn transactions<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyList>> {
        let list = PyList::empty(py);
        for transaction in self.ledger.transactions() {
            let dict = PyDict::new(py);
            dict.set_item("date", &transaction.date)?;
            dict.set_item("flag", transaction.flag.as_deref())?;
            dict.set_item("payee", transaction.payee.as_deref())?;
            dict.set_item("narration", &transaction.description)?;
            dict.set_item("file", real_name(&self.names, &transaction.source.file))?;
            dict.set_item("line", transaction.source.line)?;
            let postings = PyList::empty(py);
            for posting in &transaction.postings {
                let row = PyDict::new(py);
                row.set_item("account", &posting.account)?;
                row.set_item("flag", posting.flag.as_deref())?;
                row.set_item("line", posting.line)?;
                let amounts = PyList::empty(py);
                for amount in &posting.amounts {
                    amounts.append(amount_dict(py, amount)?)?;
                }
                row.set_item("amounts", amounts)?;
                postings.append(row)?;
            }
            dict.set_item("postings", postings)?;
            list.append(dict)?;
        }
        Ok(list)
    }

    /// Flat booked postings: `(date, account, currency, number, file, line)` tuples.
    fn postings<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyList>> {
        let list = PyList::empty(py);
        for posting in self.ledger.postings() {
            list.append((
                posting.date.as_str(),
                posting.account.as_str(),
                posting.currency.as_str(),
                posting.number.as_str(),
                real_name(&self.names, &posting.file),
                posting.line,
            ))?;
        }
        Ok(list)
    }

    /// `price` directives: `(date, commodity, number, quote, file, line)` tuples.
    fn prices<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyList>> {
        let list = PyList::empty(py);
        for price in self.ledger.prices() {
            list.append((
                price.date.as_str(),
                price.commodity.as_str(),
                price.rate.quantity.as_str(),
                price.rate.commodity.as_str(),
                real_name(&self.names, &price.file),
                price.line,
            ))?;
        }
        Ok(list)
    }

    /// The syntax pass of file `index`: a dict with `ok`, `errors`, `directives`, options and
    /// plugins. Spans are UTF-8 byte offsets; lines count from 1.
    fn syntax<'py>(&self, py: Python<'py>, index: usize) -> PyResult<Bound<'py, PyDict>> {
        let file = self
            .syntax
            .get(index)
            .ok_or_else(|| PyValueError::new_err(format!("no file at index {index}")))?;
        let starts = &file.line_starts;
        let dict = PyDict::new(py);
        dict.set_item("ok", file.ok)?;
        let errors = PyList::empty(py);
        for error in &file.errors {
            errors.append((
                error.message.as_str(),
                error.start,
                error.end,
                line_of(starts, error.start),
            ))?;
        }
        dict.set_item("errors", errors)?;
        dict.set_item("title", file.title.as_deref())?;
        dict.set_item("operating_currencies", &file.operating_currencies)?;
        dict.set_item("plugins", &file.plugins)?;
        let directives = PyList::empty(py);
        for directive in &file.directives {
            directives.append(directive_item(py, starts, directive)?)?;
        }
        dict.set_item("directives", directives)?;
        Ok(dict)
    }
}

/// Load `files` (`(name, text)` pairs, root file first) without holding the GIL.
///
/// Every pass runs one after the other on one thread with a 64 MiB stack: the engine first, then
/// the syntax pass of each file. (Side by side they were 2-4x slower on the Android emulator, and
/// the caller's own stack would have decided whether a long expression crashed the process.) Each
/// file is given to Ledgermill as Beancount whatever its name; the real names are kept for
/// findings and rows. `syntax=False` skips the syntax pass (the accounting view alone).
/// `rows=True` also builds ready transaction rows for a single file whose syntax pass succeeded
/// (see `rows.rs`). Never raises for journal problems: they are findings, syntax errors or the
/// rows' `refusal`.
#[pyfunction]
#[pyo3(signature = (files, *, syntax = true, rows = false))]
fn load(
    py: Python<'_>,
    files: Vec<(String, String)>,
    syntax: bool,
    rows: bool,
) -> PyResult<Loaded> {
    let started = Instant::now();
    let (mut loaded, built, mut timings) = py.detach(move || {
        let names: Vec<String> = files.iter().map(|(name, _)| name.clone()).collect();
        let sources: Vec<ledgermill::SourceFile> = files
            .into_iter()
            .enumerate()
            .map(|(index, (_, content))| ledgermill::SourceFile {
                name: engine_name(index),
                content,
            })
            .collect();
        on_pass_stack(move || {
            // A panic inside Ledgermill (seen with fuzzed input) must not unwind into Python as
            // a BaseException that ordinary error handling misses.
            let oversized = sources
                .iter()
                .find_map(|file| oversized_line(&file.content));
            let refused_line = oversized.map_or(0, |(line, _)| line);
            let refused = oversized.map(oversized_reason);
            let (ledger, panic) = match refused {
                Some(reason) => (ledgermill::Ledger::default(), Some(reason)),
                None => match std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
                    ledgermill::load(&sources)
                })) {
                    Ok(ledger) => (ledger, None),
                    Err(panic) => (
                        ledgermill::Ledger::default(),
                        Some(panic_reason(panic.as_ref())),
                    ),
                },
            };
            let syntax = if syntax {
                sources
                    .iter()
                    .map(|file| syntax_pass(&file.content))
                    .collect::<Vec<_>>()
            } else {
                Vec::new()
            };
            let parsed_at = started.elapsed();
            let built = match (rows, sources.as_slice(), syntax.as_slice()) {
                // The row builder must not take the process down either: a panic is a refusal.
                (true, [source], [file]) if file.ok => Some(
                    std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
                        rows::build_rows(
                            source.content.as_bytes(),
                            file,
                            panic.is_none().then_some(&ledger),
                        )
                    }))
                    .unwrap_or_else(|_| rows::RowsData::internal()),
                ),
                _ => None,
            };
            let rows_at = started.elapsed();
            let timings = vec![
                ("parse", parsed_at.as_secs_f64() * 1000.0),
                ("rows", (rows_at - parsed_at).as_secs_f64() * 1000.0),
            ];
            (
                Loaded {
                    ledger,
                    names,
                    syntax,
                    panic,
                    rows: None,
                    refused_line,
                    timings: Vec::new(),
                },
                built,
                timings,
            )
        })
    })?;
    if let Some(data) = built {
        let materialise_started = Instant::now();
        let file = &loaded.syntax[0];
        let made = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
            rows::materialise(py, &data, file)
        }))
        .unwrap_or_else(|_| {
            rows::materialise(py, &rows::RowsData::internal(), &FileSyntax::default())
        });
        loaded.rows = Some(made?.unbind());
        timings.push((
            "materialise",
            materialise_started.elapsed().as_secs_f64() * 1000.0,
        ));
    }
    loaded.timings = timings;
    Ok(loaded)
}

/// Syntax pass alone on one text (to check an edit before it is written), on the same 64 MiB
/// stack as `load`.
#[pyfunction]
fn parse_syntax(py: Python<'_>, text: String) -> PyResult<Loaded> {
    let syntax = py.detach(move || on_pass_stack(move || vec![syntax_pass(&text)]))?;
    Ok(Loaded {
        ledger: ledgermill::Ledger::default(),
        names: vec![String::new()],
        syntax,
        panic: None,
        rows: None,
        refused_line: 0,
        timings: Vec::new(),
    })
}

#[pymodule]
fn _native(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add("LEDGERMILL_VERSION", LEDGERMILL_VERSION)?;
    module.add("PARSER_VERSION", PARSER_VERSION)?;
    module.add_function(wrap_pyfunction!(load, module)?)?;
    module.add_function(wrap_pyfunction!(parse_syntax, module)?)?;
    module.add_class::<Loaded>()?;
    Ok(())
}
