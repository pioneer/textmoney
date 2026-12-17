//! Ready-to-consume transaction rows, built in Rust.
//!
//! The syntax tree (`Loaded::syntax`) is a generic tree of dicts, which Python would have to
//! validate, order, parse numbers from and turn into domain objects one value at a time. This
//! module does that work for transactions, the bulk of a journal, in Rust and without the GIL: it
//! orders the directives, computes the transaction ids, validates what the domain would refuse,
//! writes numbers as plain decimal text, counts the decimal places per currency, and then
//! materialises one tuple per transaction with `Decimal`, `date` and shared strings.
//!
//! Every journal whose syntax pass succeeds gets rows. What Rust does not judge itself goes to
//! Python as text: arithmetic expressions (`expressions`) and unusual clocks (`times`). What it
//! refuses is named (`refusal`), so there is no second way of reading a journal.
//!
//! Numbers stay exact decimal text and become `Decimal`; there is no floating point anywhere.

use std::collections::{BTreeMap, HashMap};

use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString, PyTuple};

use super::{DirectiveSyntax, Field, FileSyntax, Value, directive_item, line_of};

/// Beancount's `Decimal` context precision: a negated literal with more digits would be rounded.
const CONTEXT_DIGITS: usize = 28;

pub struct PostRow {
    account: String,
    number: String,
    currency: String,
    total: Option<String>,
    unit: Option<String>,
    price_currency: Option<String>,
}

pub struct TxRow {
    id_line: usize,
    date: (i32, u8, u8),
    clock: (u8, u8, u8),
    has_time: bool,
    payee: String,
    narration: String,
    links: Vec<String>,
    tags: Vec<String>,
    postings: Vec<PostRow>,
}

/// Decimal places seen for one currency: first position `(directive start, amount sequence)` and
/// how often each count occurred. The position lets Python merge it with the other directives in
/// exactly the order a conversion of the syntax tree meets them.
pub struct Places {
    currency: String,
    first: (usize, usize),
    counts: BTreeMap<u32, u64>,
}

/// An arithmetic expression standing where a number would: Python evaluates it and counts its
/// decimal places, at `position` among the amounts of the file.
pub struct Expression {
    currency: String,
    position: (usize, usize),
    text: String,
}

/// A `time` value that is not a plain `HH:MM[:SS]`: Python applies the shared rule to it.
pub struct Time {
    transaction: usize,
    start: usize,
    kind: &'static str,
    text: String,
}

/// The first refused transaction. The codes are `posting`, `currency` (with the currency as
/// `detail`), `price` and `internal`.
pub struct Refusal {
    start: usize,
    line: usize,
    code: &'static str,
    detail: String,
}

#[derive(Default)]
pub struct RowsData {
    transactions: Vec<TxRow>,
    places: Vec<Places>,
    expressions: Vec<Expression>,
    times: Vec<Time>,
    refusal: Option<Refusal>,
}

impl RowsData {
    /// The row builder itself failed: a refusal, never silence.
    pub fn internal() -> Self {
        Self {
            refusal: Some(Refusal {
                start: 0,
                line: 0,
                code: "internal",
                detail: String::new(),
            }),
            ..Self::default()
        }
    }
}

/// A negated literal is `=( - 12.50 )` in the syntax pass's text. Plain decimal text is what the fast
/// path hands to `Decimal`. Anything else (a real expression, a literal Python would round when
/// negating) is `None`, and Python evaluates it.
fn plain_number(text: &str) -> Option<String> {
    fn literal(text: &str) -> bool {
        let digits = text.bytes().filter(u8::is_ascii_digit).count();
        digits > 0
            && text.bytes().filter(|&byte| byte == b'.').count() <= 1
            && text
                .bytes()
                .all(|byte| byte.is_ascii_digit() || byte == b'.')
            && text.as_bytes()[0].is_ascii_digit()
    }
    match text.strip_prefix('=') {
        None => {
            let body = text.strip_prefix('-').unwrap_or(text);
            literal(body).then(|| text.to_owned())
        }
        Some(expression) => {
            let inner = expression.strip_prefix("( - ")?.strip_suffix(" )")?;
            if !literal(inner) || inner.bytes().filter(u8::is_ascii_digit).count() > CONTEXT_DIGITS
            {
                return None;
            }
            // Python negates zero to a positive zero; `-0.00` as text would stay negative.
            if inner.bytes().all(|byte| byte == b'0' || byte == b'.') {
                Some(inner.to_owned())
            } else {
                Some(format!("-{inner}"))
            }
        }
    }
}

fn scale(number: &str) -> u32 {
    number.split_once('.').map_or(0, |(_, fraction)| {
        u32::try_from(fraction.len()).unwrap_or(u32::MAX)
    })
}

/// `currency_code` of the domain keeps exactly three uppercase ASCII letters unchanged.
fn domain_currency(currency: &str) -> bool {
    currency.len() == 3 && currency.bytes().all(|byte| byte.is_ascii_uppercase())
}

fn parse_date(text: &str) -> Result<(i32, u8, u8), String> {
    let bytes = text.as_bytes();
    let digits = |range: std::ops::Range<usize>| -> Option<u32> {
        let part = bytes.get(range)?;
        part.iter().all(u8::is_ascii_digit).then(|| {
            part.iter()
                .fold(0, |acc, byte| acc * 10 + u32::from(byte - b'0'))
        })
    };
    if bytes.len() != 10 || bytes[4] != b'-' || bytes[7] != b'-' {
        return Err(format!("unusual date {text:?}"));
    }
    match (digits(0..4), digits(5..7), digits(8..10)) {
        (Some(year), Some(month), Some(day)) => Ok((
            year as i32,
            u8::try_from(month).unwrap_or(0),
            u8::try_from(day).unwrap_or(0),
        )),
        _ => Err(format!("unusual date {text:?}")),
    }
}

/// `HH:MM` or `HH:MM:SS` in ASCII digits, a valid local time; the only form judged here.
fn parse_clock(text: &str) -> Option<(u8, u8, u8)> {
    let bytes = text.as_bytes();
    let valid_shape = match bytes.len() {
        5 => bytes[2] == b':',
        8 => bytes[2] == b':' && bytes[5] == b':',
        _ => false,
    };
    let digit = |at: usize| bytes[at].is_ascii_digit().then(|| bytes[at] - b'0');
    let pair = |at: usize| Some(digit(at)? * 10 + digit(at + 1)?);
    if valid_shape {
        let hour = pair(0);
        let minute = pair(3);
        let second = if bytes.len() == 8 { pair(6) } else { Some(0) };
        if let (Some(hour), Some(minute), Some(second)) = (hour, minute, second) {
            if hour < 24 && minute < 60 && second < 60 {
                return Some((hour, minute, second));
            }
        }
    }
    None
}

/// The line the transaction id names: back over the column-0 comment lines directly above.
fn identity_line(data: &[u8], mut start: usize, mut line: usize) -> usize {
    while line > 1 {
        let Some(end) = data[..start].iter().rposition(|&byte| byte == b'\n') else {
            break;
        };
        let previous = data[..end]
            .iter()
            .rposition(|&byte| byte == b'\n')
            .map_or(0, |at| at + 1);
        if !data[previous..end].starts_with(b";") {
            break;
        }
        start = previous;
        line -= 1;
    }
    line
}

struct Counter {
    places: HashMap<String, BTreeMap<u32, u64>>,
    order: Vec<(String, (usize, usize))>,
    expressions: Vec<Expression>,
    start: usize,
    sequence: usize,
}

impl Counter {
    fn begin(&mut self, start: usize) {
        self.start = start;
        self.sequence = 0;
    }

    /// The text to hand to Python for one amount: a plain number, counted here, or the
    /// expression as it came, which Python evaluates and counts.
    fn amount(&mut self, currency: &str, text: &str) -> String {
        let position = (self.start, self.sequence);
        self.sequence += 1;
        let Some(number) = plain_number(text) else {
            self.expressions.push(Expression {
                currency: currency.to_owned(),
                position,
                text: text.to_owned(),
            });
            return text.to_owned();
        };
        if !self.places.contains_key(currency) {
            self.order.push((currency.to_owned(), position));
            self.places.insert(currency.to_owned(), BTreeMap::new());
        }
        if let Some(counts) = self.places.get_mut(currency) {
            *counts.entry(scale(&number)).or_insert(0) += 1;
        }
        number
    }

    fn meta(&mut self, meta: &[(String, Value)]) {
        for (_, (kind, text)) in meta {
            if *kind == "amount"
                && let Some((number, currency)) = text.rsplit_once(' ')
            {
                self.amount(currency, number);
            }
        }
    }
}

/// The refusals of the postings, in the order the domain checks them. On failure also the number
/// of postings up to and including the refused one.
fn check_postings(directive: &DirectiveSyntax) -> Result<(), (usize, &'static str, String)> {
    for (index, posting) in directive.postings.iter().enumerate() {
        let refused = |code, detail: &str| Err((index + 1, code, detail.to_owned()));
        let (Some(_), Some(currency), None) = (&posting.number, &posting.currency, &posting.cost)
        else {
            return refused("posting", "");
        };
        if !domain_currency(currency) {
            return refused("currency", currency);
        }
        match &posting.price {
            None => {}
            Some((_, Some(_), Some(rate_currency))) => {
                if !domain_currency(rate_currency) {
                    return refused("currency", rate_currency);
                }
            }
            Some(_) => return refused("price", ""),
        }
    }
    Ok(())
}

fn transaction_row(
    data: &[u8],
    starts: &[usize],
    directive: &DirectiveSyntax,
    counter: &mut Counter,
    index: usize,
    times: &mut Vec<Time>,
) -> Result<TxRow, (&'static str, String)> {
    counter.begin(directive.start);
    // All postings come before metadata and `time`.
    if let Err((checked, code, detail)) = check_postings(directive) {
        // A calculation that cannot be evaluated, met before the refusal, is reported instead.
        for posting in directive.postings.iter().take(checked) {
            let price = posting.price.as_ref().and_then(|price| price.1.as_ref());
            for text in posting.number.iter().chain(price) {
                if plain_number(text).is_none() {
                    counter.amount("", text);
                }
            }
        }
        return Err((code, detail));
    }
    counter.meta(&directive.meta);
    let text_field = |name: &str| match directive.fields.iter().find(|(key, _)| *key == name) {
        Some((_, Field::Text(text))) => text.clone(),
        _ => String::new(),
    };
    let mut postings = Vec::with_capacity(directive.postings.len());
    for posting in &directive.postings {
        counter.meta(&posting.meta);
        let (Some(number), Some(currency)) = (&posting.number, &posting.currency) else {
            return Err(("posting", String::new()));
        };
        let number = counter.amount(currency, number);
        let (mut total, mut unit, mut price_currency) = (None, None, None);
        if let Some((kind, Some(rate), Some(rate_currency))) = &posting.price {
            let rate = counter.amount(rate_currency, rate);
            price_currency = Some(rate_currency.clone());
            if *kind == "total" {
                total = Some(rate);
            } else {
                unit = Some(rate);
            }
        }
        postings.push(PostRow {
            account: posting.account.clone(),
            number,
            currency: currency.clone(),
            total,
            unit,
            price_currency,
        });
    }
    let mut clock = (0, 0, 0);
    let mut has_time = false;
    for (key, (kind, text)) in &directive.meta {
        if key == "time" {
            has_time = true;
            match (*kind == "string").then(|| parse_clock(text)).flatten() {
                Some(parsed) => clock = parsed,
                None => times.push(Time {
                    transaction: index,
                    start: directive.start,
                    kind,
                    text: text.clone(),
                }),
            }
        }
    }
    let line = identity_line(data, directive.start, line_of(starts, directive.start));
    Ok(TxRow {
        id_line: line,
        date: parse_date(&directive.date).map_err(|_| ("internal", String::new()))?,
        clock,
        has_time,
        payee: text_field("payee"),
        narration: text_field("narration"),
        links: directive.links.clone(),
        tags: directive.tags.clone(),
        postings,
    })
}

/// Everything that needs no Python: ordered, validated transaction rows and decimal places, up
/// to the first refused transaction.
pub fn build_rows(data: &[u8], file: &FileSyntax) -> RowsData {
    let mut directives: Vec<&DirectiveSyntax> = file
        .directives
        .iter()
        .filter(|directive| directive.kind == "transaction")
        .collect();
    directives.sort_by_key(|directive| directive.start);
    let mut counter = Counter {
        places: HashMap::new(),
        order: Vec::new(),
        expressions: Vec::new(),
        start: 0,
        sequence: 0,
    };
    let mut transactions = Vec::with_capacity(directives.len());
    let mut times = Vec::new();
    let mut refusal = None;
    for directive in directives {
        let index = transactions.len();
        match transaction_row(
            data,
            &file.line_starts,
            directive,
            &mut counter,
            index,
            &mut times,
        ) {
            Ok(row) => transactions.push(row),
            Err((code, detail)) => {
                refusal = Some(Refusal {
                    start: directive.start,
                    line: line_of(&file.line_starts, directive.start),
                    code,
                    detail,
                });
                break;
            }
        }
    }
    let Counter {
        mut places,
        order,
        expressions,
        ..
    } = counter;
    let places = order
        .into_iter()
        .filter_map(|(currency, first)| {
            places.remove(&currency).map(|counts| Places {
                currency,
                first,
                counts,
            })
        })
        .collect();
    RowsData {
        transactions,
        places,
        expressions,
        times,
        refusal,
    }
}

/// Shared immutable Python values: the same account, currency, date or text is one object.
struct Shared<'py> {
    py: Python<'py>,
    texts: HashMap<String, Bound<'py, PyString>>,
    dates: HashMap<(i32, u8, u8), Bound<'py, PyAny>>,
    stamps: HashMap<((i32, u8, u8), (u8, u8, u8)), Bound<'py, PyString>>,
    date: Bound<'py, PyAny>,
    decimal: Bound<'py, PyAny>,
}

impl<'py> Shared<'py> {
    fn new(py: Python<'py>) -> PyResult<Self> {
        Ok(Self {
            py,
            texts: HashMap::new(),
            dates: HashMap::new(),
            stamps: HashMap::new(),
            date: py.import("datetime")?.getattr("date")?,
            decimal: py.import("decimal")?.getattr("Decimal")?,
        })
    }

    fn text(&mut self, text: &str) -> Bound<'py, PyString> {
        if let Some(found) = self.texts.get(text) {
            return found.clone();
        }
        let created = PyString::new(self.py, text);
        self.texts.insert(text.to_owned(), created.clone());
        created
    }

    /// A `Decimal`, or the text of an expression that Python still has to evaluate.
    fn decimal(&self, text: &str) -> PyResult<Bound<'py, PyAny>> {
        if text.starts_with('=') {
            return Ok(PyString::new(self.py, text).into_any());
        }
        self.decimal.call1((text,))
    }

    fn date(&mut self, key: (i32, u8, u8)) -> PyResult<Bound<'py, PyAny>> {
        if let Some(found) = self.dates.get(&key) {
            return Ok(found.clone());
        }
        let created = self.date.call1((key.0, key.1, key.2))?;
        self.dates.insert(key, created.clone());
        Ok(created)
    }

    fn stamp(&mut self, date: (i32, u8, u8), clock: (u8, u8, u8)) -> Bound<'py, PyString> {
        let key = (date, clock);
        if let Some(found) = self.stamps.get(&key) {
            return found.clone();
        }
        let created = PyString::new(
            self.py,
            &format!(
                "{:04}-{:02}-{:02}T{:02}:{:02}:{:02}",
                date.0, date.1, date.2, clock.0, clock.1, clock.2
            ),
        );
        self.stamps.insert(key, created.clone());
        created
    }

    fn texts_tuple(&mut self, items: &[String]) -> PyResult<Bound<'py, PyTuple>> {
        let values: Vec<_> = items.iter().map(|item| self.text(item)).collect();
        PyTuple::new(self.py, values)
    }
}

/// Python objects for the rows. Holds the GIL, so this is the cost of crossing the boundary.
///
/// Result: a dict with `transactions` (one tuple each: id, date, timestamp, payee, narration,
/// postings, links, tags, has_time; a posting is the argument list of the domain's `Posting`,
/// with the text of an expression where a number is one), `places` (currency, first position,
/// `(places, count)` pairs), `expressions` (currency, position, text), `times` (transaction
/// index, directive start, value type, text), `refusal` (`None` or start, line, code, detail),
/// and `others`, the remaining directives in the `syntax()` dict form (they are few, and Python
/// applies the same rules).
pub fn materialise<'py>(
    py: Python<'py>,
    rows: &RowsData,
    file: &FileSyntax,
) -> PyResult<Bound<'py, PyDict>> {
    let mut shared = Shared::new(py)?;
    let result = PyDict::new(py);
    let transactions = PyList::empty(py);
    for (index, row) in rows.transactions.iter().enumerate() {
        let mut postings = Vec::with_capacity(row.postings.len());
        for posting in &row.postings {
            let optional =
                |shared: &Shared<'py>, value: &Option<String>| -> PyResult<Bound<'py, PyAny>> {
                    match value {
                        Some(text) => shared.decimal(text),
                        None => Ok(py.None().into_bound(py)),
                    }
                };
            let price_currency = match &posting.price_currency {
                Some(currency) => shared.text(currency).into_any(),
                None => py.None().into_bound(py),
            };
            postings.push(PyTuple::new(
                py,
                [
                    shared.text(&posting.account).into_any(),
                    shared.decimal(&posting.number)?,
                    shared.text(&posting.currency).into_any(),
                    optional(&shared, &posting.total)?,
                    price_currency,
                    optional(&shared, &posting.unit)?,
                ],
            )?);
        }
        let id = format!("source-{index}-line-{}", row.id_line);
        let item = PyTuple::new(
            py,
            [
                PyString::new(py, &id).into_any(),
                shared.date(row.date)?,
                shared.stamp(row.date, row.clock).into_any(),
                shared.text(&row.payee).into_any(),
                shared.text(&row.narration).into_any(),
                PyTuple::new(py, postings)?.into_any(),
                shared.texts_tuple(&row.links)?.into_any(),
                shared.texts_tuple(&row.tags)?.into_any(),
                pyo3::types::PyBool::new(py, row.has_time)
                    .to_owned()
                    .into_any(),
            ],
        )?;
        transactions.append(item)?;
    }
    result.set_item("transactions", transactions)?;
    let places = PyList::empty(py);
    for item in &rows.places {
        let counts: Vec<(u32, u64)> = item.counts.iter().map(|(&k, &v)| (k, v)).collect();
        places.append((item.currency.as_str(), item.first, counts))?;
    }
    result.set_item("places", places)?;
    let expressions = PyList::empty(py);
    for item in &rows.expressions {
        expressions.append((item.currency.as_str(), item.position, item.text.as_str()))?;
    }
    result.set_item("expressions", expressions)?;
    let times = PyList::empty(py);
    for item in &rows.times {
        times.append((item.transaction, item.start, item.kind, item.text.as_str()))?;
    }
    result.set_item("times", times)?;
    let refusal = rows
        .refusal
        .as_ref()
        .map(|item| (item.start, item.line, item.code, item.detail.as_str()));
    result.set_item("refusal", refusal)?;
    let others = PyList::empty(py);
    for directive in file
        .directives
        .iter()
        .filter(|directive| directive.kind != "transaction")
    {
        others.append(directive_item(py, &file.line_starts, directive)?)?;
    }
    result.set_item("others", others)?;
    Ok(result)
}
