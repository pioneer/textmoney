# textmoney-engine

TextMoney's accounting engine: a PyO3 binding over pinned, unmodified upstream
[Ledgermill](https://crates.io/crates/ledgermill) and the parser it depends on. The app reads
journals with it when **Settings → Advanced → Open journals with the new engine** is on, and **Run
Beancount diagnostics** checks it.

- `src/` is the Rust binding, `python/textmoney_engine/` the Python wrapper. The package never
  imports `app`.
- `uv sync` builds it from this folder with Rust (`rust-toolchain.toml`). Android, Linux and
  Windows apps get a wheel that `uv run inv build-*` builds first (`tools/engine_build.py`).
- Run `cargo` and `maturin` from this folder: `.cargo/config.toml` keeps output in `build/engine`.
- Every build uses `--locked`. Licence policy: `cargo deny check`.

## Changing it

1. Change the code or a pinned version, then raise `+textmoney.N` in `pyproject.toml` and the four
   `textmoney-engine==` pins of the root `pyproject.toml`.
2. After a dependency change run `uv run inv engine-notices` and commit
   `src/app/notices/engine.txt`.
3. Run `uv lock`.
4. Run the [accounting engine checks](../docs/testing.md#accounting-engine-checks) against
   official Beancount and settle every new difference they report.
