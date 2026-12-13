from __future__ import annotations

import sys

from designoo_contracts.parity.harness import run_full_parity_suite


def main() -> int:
    report = run_full_parity_suite()
    print(
        f"DESIGNOO TS <-> Python Parity Summary: "
        f"{report.passed_checks}/{report.total_checks} checks passed across {len(report.category_counts)} categories"
    )
    for category, count in sorted(report.category_counts.items()):
        print(f"  - {category}: {count} checks")
    if not report.ok:
        print("\nParity mismatches:")
        for m in report.mismatches:
            print(f"  * {m}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
