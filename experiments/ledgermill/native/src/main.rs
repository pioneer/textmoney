//! Variant B of the issue #104 benchmark: load Beancount files with upstream Ledgermill and
//! print every booked posting as `date\taccount\tcurrency\tnumber`, numbers exactly as
//! Ledgermill reports them. Summing is left to the caller, in exact decimals.
//!
//! Usage: `ledgermill-native-bench ROOT.beancount [MORE.beancount ...]`
//! Timing and finding counts go to stderr as one `key=value` line.

use std::io::{BufWriter, Write};
use std::process::ExitCode;
use std::time::Instant;

fn main() -> ExitCode {
    let paths: Vec<String> = std::env::args().skip(1).collect();
    if paths.is_empty() {
        eprintln!("usage: ledgermill-native-bench ROOT.beancount [MORE.beancount ...]");
        return ExitCode::from(2);
    }
    let read_started = Instant::now();
    let mut files = Vec::with_capacity(paths.len());
    for path in &paths {
        match std::fs::read_to_string(path) {
            Ok(content) => files.push(ledgermill::SourceFile {
                name: path.clone(),
                content,
            }),
            Err(error) => {
                eprintln!("cannot read {path}: {error}");
                return ExitCode::from(2);
            }
        }
    }
    let read = read_started.elapsed();
    let load_started = Instant::now();
    let ledger = ledgermill::load(&files);
    let load = load_started.elapsed();
    let errors = ledger
        .check()
        .iter()
        .filter(|finding| matches!(finding.severity, ledgermill::Severity::Error))
        .count();
    let stdout = std::io::stdout();
    let mut out = BufWriter::new(stdout.lock());
    let write_started = Instant::now();
    for posting in ledger.postings() {
        if writeln!(
            out,
            "{}\t{}\t{}\t{}",
            posting.date, posting.account, posting.currency, posting.number
        )
        .is_err()
        {
            return ExitCode::from(1);
        }
    }
    if out.flush().is_err() {
        return ExitCode::from(1);
    }
    eprintln!(
        "read_ms={:.3} load_ms={:.3} write_ms={:.3} transactions={} postings={} findings={} errors={}",
        read.as_secs_f64() * 1000.0,
        load.as_secs_f64() * 1000.0,
        write_started.elapsed().as_secs_f64() * 1000.0,
        ledger.transactions().len(),
        ledger.postings().len(),
        ledger.check().len(),
        errors,
    );
    for finding in ledger.check().iter().take(20) {
        eprintln!(
            "finding {} {:?} {}:{} {}",
            finding.code, finding.severity, finding.file, finding.line, finding.message
        );
    }
    ExitCode::SUCCESS
}
