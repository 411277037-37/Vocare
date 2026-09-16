import type { Reporter, TestCase, TestResult, FullResult } from "@playwright/test/reporter";
import { mkdirSync, writeFileSync } from "node:fs";

/** Allowlisted report: no errors, call logs, URLs, headers, attachments or stdout. */
export default class SafeReporter implements Reporter {
  rows: { title: string; status: string; durationMs: number }[] = [];
  onTestEnd(test: TestCase, result: TestResult) {
    const row = { title: test.title, status: result.status, durationMs: result.duration };
    this.rows.push(row);
    console.log(`${row.status}: ${row.title}`);
    // File/line is enough to locate a failed assertion without its secret values.
    for (const error of result.errors) {
      const location = error.location;
      if (location) console.log(`Assertion location: line ${location.line}, column ${location.column}`);
    }
  }
  onEnd(result: FullResult) {
    mkdirSync("e2e-artifacts", { recursive: true });
    writeFileSync("e2e-artifacts/report.json", JSON.stringify({ status: result.status, tests: this.rows }, null, 2));
    console.log(`E2E ${result.status}: ${this.rows.length} tests; retries disabled`);
  }
  onError() { console.error("E2E runner failed; raw error suppressed to protect credentials"); }
  onStdOut() {}
  onStdErr() {}
}
