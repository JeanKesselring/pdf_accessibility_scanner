from __future__ import annotations
import sys
import click
from scanner.scanner import Scanner
from scanner.report import ReportBuilder


@click.group()
def cli():
    """PDF Accessibility Scanner — check PDFs against WCAG, PDF/UA, and Matterhorn criteria."""


@cli.command()
@click.argument("pdf_path", type=click.Path(exists=True, readable=True))
@click.option("--output-file", "-o", default=None, help="Write JSON report to this file.")
@click.option("--skip-ai", is_flag=True, default=False, help="Skip Ollama/AI-powered checks.")
@click.option("--ollama-model", default="gemma4:e2b", show_default=True, help="Ollama model name.")
@click.option("--ollama-url", default="http://localhost:11434", show_default=True, help="Ollama base URL.")
@click.option("--verbose", "-v", is_flag=True, default=False, help="Print per-check progress to stderr.")
def check(pdf_path, output_file, skip_ai, ollama_model, ollama_url, verbose):
    """Scan a PDF file for accessibility issues and output a JSON report."""
    scanner = Scanner(
        skip_ai=skip_ai,
        ollama_model=ollama_model,
        ollama_url=ollama_url,
        verbose=verbose,
    )

    if verbose:
        click.echo(f"Scanning: {pdf_path}", err=True)

    report = scanner.scan(pdf_path)
    json_output = ReportBuilder.to_json(report)

    if output_file:
        ReportBuilder.write(report, output_file)
        if verbose:
            click.echo(f"Report written to: {output_file}", err=True)
    else:
        click.echo(json_output)

    s = report.summary
    if verbose:
        click.echo(
            f"\nSummary: {s['total']} checks — "
            f"{s['passed']} passed, {s['failed']} failed, "
            f"{s['warnings']} warnings, {s['errors']} errors.",
            err=True,
        )

    if s["errors"] > 0:
        sys.exit(2)
    elif s["failed"] > 0:
        sys.exit(1)
    sys.exit(0)


if __name__ == "__main__":
    cli()
