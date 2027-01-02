"""Verify that every required invariant and crash test ran and passed.

Reads the applicability map (default: tests/invariants.toml) and the JUnit XML
reports produced by the test jobs (`unit`, `integration`, `crash`, `e2e`).
Exits 0 only when every test required for `current_milestone` is present in its
assigned report, passed cleanly, carries no forbidden markers (`xfail`,
`quarantine`), has no conflicting duplicate outcomes, and every report testcase
includes the required marker properties written by the root conftest.py hook.

See docs/specs/Test_Automation_Strategy.md section 3.

Usage:
    python tools/check_invariant_tests.py \\
        --map tests/invariants.toml \\
        --report unit=reports/unit.xml \\
        --report integration=reports/integration.xml \\
        --report crash=reports/crash.xml \\
        --report e2e=reports/e2e.xml

Standard library only.
"""

from __future__ import annotations

import argparse
import sys
import tomllib
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

VALID_REPORTS = ("unit", "integration", "crash", "e2e")
REQUIRED_MILESTONES = ("M2", "M3", "M4")
MILESTONE_ORDER = {"M0": 0, "M1": 1, "M2": 2, "M3": 3, "M4": 4, "M5": 5}
VALID_STATUSES = ("review_criterion", "not_yet_applicable")
REQUIRED_PROPERTIES = ("quarantine", "safety", "xfail")
UNIQUE_PROPERTIES = (*REQUIRED_PROPERTIES, "nodeid")
BOOL_STRINGS = {"true": True, "false": False}
OUTCOME_MESSAGES = {
    "failed": "failed",
    "error": "errored during execution",
    "skipped": "was skipped",
    "xfailed": "was an expected failure (xfailed)",
    "xpassed": "unexpectedly passed (xpassed)",
}


@dataclass(frozen=True)
class RequiredTest:
    """One required test entry from tests/invariants.toml."""

    label: str
    test_id: str
    report: str


@dataclass(frozen=True)
class ApplicabilityMap:
    """Validated applicability map loaded from TOML."""

    current_milestone: str
    required_tests: tuple[RequiredTest, ...]
    all_listed_ids: frozenset[str]
    errors: tuple[str, ...]


@dataclass(frozen=True)
class TestCaseResult:
    """Parsed outcome and marker properties for a single JUnit <testcase>."""

    report: str
    nodeid: str | None
    file_attr: str
    classname: str
    name: str
    outcome: str
    quarantine: bool
    safety: bool
    xfail: bool

    @property
    def display_id(self) -> str:
        if self.nodeid:
            return self.nodeid
        if self.classname and self.name:
            return f"{self.classname}::{self.name}"
        return self.name or self.classname or "<unnamed>"

    @property
    def canonical_key(self) -> tuple[str, ...]:
        if self.nodeid:
            return ("nodeid", self.nodeid)
        if self.file_attr:
            return ("junit", _normalize_path_separators(self.file_attr), self.classname, self.name)
        return ("junit", self.classname, self.name)


class ConfigError(ValueError):
    """Raised when the applicability map or CLI arguments are invalid."""


def _normalize_path_separators(path: str) -> str:
    return path.replace("\\", "/")


def _split_nodeid(nodeid: str) -> list[str]:
    """Split a pytest node ID on '::' outside parameter brackets '[...]'."""
    parts: list[str] = []
    start = 0
    bracket_depth = 0
    i = 0
    length = len(nodeid)
    while i < length:
        ch = nodeid[i]
        if ch == "[":
            bracket_depth += 1
        elif ch == "]" and bracket_depth > 0:
            bracket_depth -= 1
        elif bracket_depth == 0 and ch == ":" and i + 1 < length and nodeid[i + 1] == ":":
            parts.append(nodeid[start:i])
            i += 2
            start = i
            continue
        i += 1
    parts.append(nodeid[start:])
    return parts


def _expected_junit_identity(nodeid: str) -> tuple[str, str, str]:
    """Return (posix_file, expected_classname, expected_name) for a pytest node ID."""
    parts = _split_nodeid(nodeid)
    file_part = _normalize_path_separators(parts[0])
    module_part = file_part.removesuffix(".py")
    module_dotted = module_part.replace("/", ".")
    class_parts = parts[1:-1]
    expected_classname = ".".join([module_dotted, *class_parts])
    expected_name = parts[-1]
    return file_part, expected_classname, expected_name


def _matches_required_id(tc: TestCaseResult, required_id: str) -> bool:
    """Match a parsed testcase to a required pytest node ID without substring matching."""
    if tc.nodeid is not None:
        return tc.nodeid == required_id
    expected_file, expected_classname, expected_name = _expected_junit_identity(required_id)
    if tc.classname != expected_classname or tc.name != expected_name:
        return False
    return not (tc.file_attr and _normalize_path_separators(tc.file_attr) != expected_file)


def _is_protected_test_id(test_id: str, listed_ids: frozenset[str]) -> bool:
    """Return True if a test may never be quarantined (Test Automation Strategy §7.1)."""
    if test_id in listed_ids:
        return True
    normalized = _normalize_path_separators(test_id)
    if normalized.startswith("tests/crash_scenarios/"):
        return True
    parts = _split_nodeid(normalized)
    return len(parts) >= 2 and parts[-1].startswith("test_invariant_")


def _is_protected_testcase(tc: TestCaseResult, listed_ids: frozenset[str]) -> bool:
    """Return True if a testcase may never be quarantined (Test Automation Strategy §7.1)."""
    if tc.nodeid is not None:
        return _is_protected_test_id(tc.nodeid, listed_ids)
    file_norm = _normalize_path_separators(tc.file_attr)
    return (
        tc.classname.startswith("tests.crash_scenarios.")
        or file_norm.startswith("tests/crash_scenarios/")
        or tc.name.startswith("test_invariant_")
    )


def _has_conflicting_results(matches: list[TestCaseResult]) -> bool:
    return len({m.outcome for m in matches}) > 1 or len({(m.quarantine, m.xfail) for m in matches}) > 1


def _validate_test_list(
    *,
    label: str,
    raw_tests: Any,
    default_milestone: str,
    current_milestone: str,
    require_non_empty: bool = True,
    required_tests: list[RequiredTest],
    all_listed_ids: set[str],
    seen_assignments: dict[str, tuple[str, str]],
    errors: list[str],
) -> int:
    if raw_tests is None:
        if require_non_empty:
            errors.append(f"{label}: required at milestone {current_milestone} but lists no test IDs")
        return 0
    if not isinstance(raw_tests, list):
        errors.append(f"{label}: 'tests' must be a list of tables with 'id' and 'report'")
        return 0

    applicable_count = 0
    for index, entry in enumerate(raw_tests):
        entry_label = f"{label}.tests[{index}]"
        if not isinstance(entry, dict):
            errors.append(f"{entry_label}: entry must be a table with 'id' and 'report'")
            continue
        test_id = entry.get("id")
        report = entry.get("report")
        entry_milestone = entry.get("required_from", default_milestone)

        if not isinstance(test_id, str) or not test_id or test_id != test_id.strip() or "::" not in test_id:
            errors.append(f"{entry_label}: 'id' must be a full pytest node ID containing '::', got {test_id!r}")
            continue
        if report not in VALID_REPORTS:
            errors.append(
                f"{entry_label} ({test_id}): invalid report {report!r}; expected one of {', '.join(VALID_REPORTS)}"
            )
            continue
        if entry_milestone not in REQUIRED_MILESTONES:
            errors.append(
                f"{entry_label} ({test_id}): invalid required_from {entry_milestone!r}; "
                f"expected one of {', '.join(REQUIRED_MILESTONES)}"
            )
            continue

        all_listed_ids.add(test_id)
        if MILESTONE_ORDER[entry_milestone] > MILESTONE_ORDER[current_milestone]:
            continue

        applicable_count += 1
        previous = seen_assignments.get(test_id)
        if previous is not None and previous[0] != report:
            errors.append(
                f"{label}: test '{test_id}' is assigned to conflicting reports "
                f"'{previous[0]}' ({previous[1]}) and '{report}' ({label})"
            )
            continue
        seen_assignments[test_id] = (report, label)
        required_tests.append(RequiredTest(label=label, test_id=test_id, report=report))

    if require_non_empty and applicable_count == 0:
        errors.append(f"{label}: required at milestone {current_milestone} but lists no test IDs")
    return applicable_count


def _validate_entry(
    *,
    label: str,
    entry: Any,
    current_milestone: str,
    required_tests: list[RequiredTest],
    all_listed_ids: set[str],
    seen_assignments: dict[str, tuple[str, str]],
    errors: list[str],
) -> bool:
    """Validate one invariant, crash, provider, or scope entry. Returns True if active now."""
    if not isinstance(entry, dict):
        errors.append(f"{label}: entry must be a TOML table")
        return False

    has_required_from = "required_from" in entry
    has_status = "status" in entry
    if has_required_from == has_status:
        errors.append(f"{label}: must specify exactly one of 'required_from' or 'status'")
        return False

    if has_status:
        status = entry["status"]
        if status not in VALID_STATUSES:
            errors.append(f"{label}: invalid status {status!r}; expected one of {', '.join(VALID_STATUSES)}")
        elif status == "not_yet_applicable":
            reason = entry.get("reason")
            if not isinstance(reason, str) or not reason.strip():
                errors.append(f"{label}: status 'not_yet_applicable' requires a non-empty 'reason'")
        return False

    required_from = entry["required_from"]
    if required_from not in REQUIRED_MILESTONES:
        errors.append(
            f"{label}: invalid required_from {required_from!r}; expected one of {', '.join(REQUIRED_MILESTONES)}"
        )
        return False

    is_active = MILESTONE_ORDER[required_from] <= MILESTONE_ORDER[current_milestone]
    subgroups_checked = False
    active_subgroups = 0
    for group_key in ("providers", "scopes"):
        if group_key not in entry:
            continue
        subgroups_checked = True
        group = entry[group_key]
        if not isinstance(group, dict) or not group:
            errors.append(f"{label}.{group_key}: must be a non-empty table")
            continue
        for sub_name, sub_entry in group.items():
            if _validate_entry(
                label=f"{label}.{group_key}.{sub_name}",
                entry=sub_entry,
                current_milestone=current_milestone,
                required_tests=required_tests,
                all_listed_ids=all_listed_ids,
                seen_assignments=seen_assignments,
                errors=errors,
            ):
                active_subgroups += 1

    if subgroups_checked:
        top_tests = 0
        if entry.get("tests"):
            top_tests = _validate_test_list(
                label=label,
                raw_tests=entry["tests"],
                default_milestone=required_from,
                current_milestone=current_milestone,
                required_tests=required_tests,
                all_listed_ids=all_listed_ids,
                seen_assignments=seen_assignments,
                errors=errors,
            )
        if is_active and active_subgroups == 0 and top_tests == 0:
            errors.append(f"{label}: required at milestone {current_milestone} but has no active providers/scopes")
        return is_active

    _validate_test_list(
        label=label,
        raw_tests=entry.get("tests"),
        default_milestone=required_from,
        current_milestone=current_milestone,
        require_non_empty=is_active,
        required_tests=required_tests,
        all_listed_ids=all_listed_ids,
        seen_assignments=seen_assignments,
        errors=errors,
    )
    return is_active


def load_applicability_map(map_path: Path) -> ApplicabilityMap:
    """Load and validate tests/invariants.toml."""
    if not map_path.is_file():
        raise ConfigError(f"applicability map not found: {map_path}")
    try:
        data = tomllib.loads(map_path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"malformed TOML in applicability map {map_path}: {exc}") from exc

    current_milestone = data.get("current_milestone")
    if current_milestone not in MILESTONE_ORDER:
        raise ConfigError(
            f"invalid or missing current_milestone {current_milestone!r} in {map_path}; "
            f"expected one of {', '.join(MILESTONE_ORDER)}"
        )

    errors: list[str] = []
    required_tests: list[RequiredTest] = []
    all_listed_ids: set[str] = set()
    seen_assignments: dict[str, tuple[str, str]] = {}

    invariants = data.get("invariant")
    if not isinstance(invariants, dict) or not invariants:
        errors.append(f"{map_path}: missing or empty [invariant] table")
    else:
        for inv_key, inv_entry in invariants.items():
            _validate_entry(
                label=f"invariant.{inv_key}",
                entry=inv_entry,
                current_milestone=current_milestone,
                required_tests=required_tests,
                all_listed_ids=all_listed_ids,
                seen_assignments=seen_assignments,
                errors=errors,
            )

    crash = data.get("crash")
    if crash is None:
        errors.append(f"{map_path}: missing [crash] table")
    else:
        _validate_entry(
            label="crash",
            entry=crash,
            current_milestone=current_milestone,
            required_tests=required_tests,
            all_listed_ids=all_listed_ids,
            seen_assignments=seen_assignments,
            errors=errors,
        )

    return ApplicabilityMap(
        current_milestone=current_milestone,
        required_tests=tuple(required_tests),
        all_listed_ids=frozenset(all_listed_ids),
        errors=tuple(errors),
    )


def _iter_testcases(element: ET.Element) -> list[ET.Element]:
    if element.tag == "testcase":
        return [element]
    cases: list[ET.Element] = []
    for child in element:
        if child.tag in ("testsuite", "testsuites", "testcase"):
            cases.extend(_iter_testcases(child))
    return cases


def _classify_outcome(tc: ET.Element) -> str:
    error_el = tc.find("error")
    if error_el is not None:
        return "error"
    failure_el = tc.find("failure")
    if failure_el is not None:
        message = failure_el.attrib.get("message", "")
        text = failure_el.text or ""
        if "[XPASS(strict)]" in message or "[XPASS(strict)]" in text:
            return "xpassed"
        return "failed"
    skipped_el = tc.find("skipped")
    if skipped_el is not None:
        if skipped_el.attrib.get("type") == "pytest.xfail":
            return "xfailed"
        return "skipped"
    return "passed"


def parse_junit_report(report_name: str, report_path: Path) -> tuple[list[TestCaseResult], list[str]]:
    """Parse a JUnit XML report and validate required marker properties on every testcase."""
    errors: list[str] = []
    if not report_path.is_file():
        return [], [f"report '{report_name}': file not found: {report_path}"]

    try:
        tree = ET.parse(report_path)
    except ET.ParseError as exc:
        return [], [f"report '{report_name}' ({report_path}): malformed JUnit XML: {exc}"]
    except OSError as exc:
        return [], [f"report '{report_name}' ({report_path}): cannot read file: {exc}"]

    root = tree.getroot()
    if root.tag not in ("testsuite", "testsuites"):
        return [], [
            (
                f"report '{report_name}' ({report_path}): malformed JUnit XML: "
                f"unexpected root element <{root.tag}>; expected <testsuite> or <testsuites>"
            )
        ]

    results: list[TestCaseResult] = []
    for tc in _iter_testcases(root):
        classname = tc.attrib.get("classname", "")
        name = tc.attrib.get("name", "")
        file_attr = tc.attrib.get("file", "")

        props: dict[str, str] = {}
        duplicate_props: list[str] = []
        props_el = tc.find("properties")
        if props_el is not None:
            for prop_el in props_el.findall("property"):
                prop_name = prop_el.attrib.get("name")
                if prop_name is None:
                    continue
                if prop_name in UNIQUE_PROPERTIES and prop_name in props:
                    duplicate_props.append(prop_name)
                props[prop_name] = prop_el.attrib.get("value", "")

        nodeid_raw = props.get("nodeid")
        nodeid = nodeid_raw if isinstance(nodeid_raw, str) and nodeid_raw.strip() else None
        display = nodeid or (f"{classname}::{name}" if classname and name else name or classname or "<unnamed>")

        if duplicate_props:
            errors.append(
                f"report '{report_name}': testcase '{display}' has duplicate marker properties: "
                f"{', '.join(sorted(set(duplicate_props)))}"
            )
            continue

        missing_props = [prop for prop in REQUIRED_PROPERTIES if prop not in props]
        if missing_props:
            errors.append(
                f"report '{report_name}': testcase '{display}' is missing required marker properties: "
                f"{', '.join(missing_props)} (report must be produced with the root conftest.py hook)"
            )
            continue

        parsed_bools: dict[str, bool] = {}
        invalid_bool = False
        for prop in REQUIRED_PROPERTIES:
            raw_val = props[prop].strip().lower()
            if raw_val not in BOOL_STRINGS:
                errors.append(
                    f"report '{report_name}': testcase '{display}' has invalid value "
                    f"{props[prop]!r} for marker property '{prop}' (expected 'true' or 'false')"
                )
                invalid_bool = True
            else:
                parsed_bools[prop] = BOOL_STRINGS[raw_val]
        if invalid_bool:
            continue

        results.append(
            TestCaseResult(
                report=report_name,
                nodeid=nodeid,
                file_attr=file_attr,
                classname=classname,
                name=name,
                outcome=_classify_outcome(tc),
                quarantine=parsed_bools["quarantine"],
                safety=parsed_bools["safety"],
                xfail=parsed_bools["xfail"],
            )
        )

    return results, errors


def _format_outcome_error(req: RequiredTest, tc: TestCaseResult) -> list[str]:
    """Return all failure diagnostics for a matched required testcase."""
    messages: list[str] = []
    prefix = f"{req.label}: required test '{req.test_id}' in report '{req.report}'"

    if tc.quarantine:
        messages.append(f"{prefix} is quarantined (forbidden on required tests)")

    outcome_msg = OUTCOME_MESSAGES.get(tc.outcome)
    if outcome_msg is not None:
        messages.append(f"{prefix} {outcome_msg}")

    if tc.xfail and tc.outcome not in ("xfailed", "xpassed"):
        messages.append(f"{prefix} carries forbidden xfail marker (outcome: {tc.outcome})")

    return messages


def evaluate_reports(app_map: ApplicabilityMap, report_paths: dict[str, Path]) -> list[str]:
    """Validate all reports against the applicability map and return diagnostic errors."""
    errors = list(app_map.errors)

    for report_name in report_paths:
        if report_name not in VALID_REPORTS:
            errors.append(f"unknown report name '{report_name}'; expected one of {', '.join(VALID_REPORTS)}")

    required_report_names = sorted({req.report for req in app_map.required_tests})
    for report_name in required_report_names:
        if report_name not in report_paths:
            errors.append(f"missing required report '{report_name}' (pass --report {report_name}=<path>)")

    parsed_by_report: dict[str, list[TestCaseResult]] = {}
    all_cases: list[TestCaseResult] = []
    for report_name, report_path in sorted(report_paths.items()):
        if report_name not in VALID_REPORTS:
            continue
        cases, report_errors = parse_junit_report(report_name, report_path)
        errors.extend(report_errors)
        parsed_by_report[report_name] = cases
        all_cases.extend(cases)

    # Check duplicate test IDs with conflicting outcomes across all reports.
    by_canonical: dict[tuple[str, ...], list[TestCaseResult]] = defaultdict(list)
    for tc in all_cases:
        by_canonical[tc.canonical_key].append(tc)

    conflicting_case_ids: set[int] = set()
    for matches in by_canonical.values():
        if len(matches) < 2 or not _has_conflicting_results(matches):
            continue
        conflicting_case_ids.update(id(m) for m in matches)
        display = matches[0].display_id
        details = ", ".join(f"{m.report}={m.outcome}" for m in matches)
        errors.append(f"duplicate test '{display}' has conflicting results: {details}")

    # Enforce no quarantine on crash or invariant-named tests even if not yet required in this milestone.
    required_id_set = {req.test_id for req in app_map.required_tests}
    for tc in all_cases:
        if not tc.quarantine:
            continue
        if (tc.nodeid or tc.display_id) in required_id_set:
            continue
        if _is_protected_testcase(tc, app_map.all_listed_ids):
            errors.append(f"report '{tc.report}': protected test '{tc.display_id}' is quarantined (forbidden)")

    # Validate each required test against its assigned report (and check cross-report conflicts).
    for req in app_map.required_tests:
        if req.report not in parsed_by_report:
            continue

        all_matching = [tc for tc in all_cases if _matches_required_id(tc, req.test_id)]
        if (
            len(all_matching) > 1
            and _has_conflicting_results(all_matching)
            and not all(id(m) in conflicting_case_ids for m in all_matching)
        ):
            details = ", ".join(f"{m.report}={m.outcome}" for m in all_matching)
            errors.append(f"{req.label}: duplicate test '{req.test_id}' has conflicting results: {details}")

        assigned_matches = [tc for tc in parsed_by_report[req.report] if _matches_required_id(tc, req.test_id)]
        if not assigned_matches:
            other_reports = sorted({tc.report for tc in all_matching if tc.report != req.report})
            if other_reports:
                errors.append(
                    f"{req.label}: required test '{req.test_id}' not found in assigned report '{req.report}' "
                    f"(found in: {', '.join(other_reports)})"
                )
            else:
                errors.append(f"{req.label}: missing required test '{req.test_id}' (expected in report '{req.report}')")
            continue

        for tc in assigned_matches:
            errors.extend(_format_outcome_error(req, tc))

    return errors


def _parse_report_arg(raw: str) -> tuple[str, Path]:
    if "=" not in raw:
        raise argparse.ArgumentTypeError(f"expected NAME=PATH for --report, got {raw!r}")
    name, path_str = raw.split("=", 1)
    name = name.strip()
    path_str = path_str.strip()
    if not name or not path_str:
        raise argparse.ArgumentTypeError(f"expected non-empty NAME=PATH for --report, got {raw!r}")
    return name, Path(path_str)


def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument(
        "--map",
        dest="map_path",
        type=Path,
        default=Path("tests/invariants.toml"),
        help="path to invariants applicability map (default: tests/invariants.toml)",
    )
    parser.add_argument(
        "--report",
        dest="reports",
        action="append",
        default=[],
        type=_parse_report_arg,
        metavar="NAME=PATH",
        help="JUnit XML report mapping (repeatable), e.g. --report unit=reports/unit.xml",
    )
    args = parser.parse_args(argv)

    report_paths: dict[str, Path] = {}
    for name, path in args.reports:
        if name in report_paths:
            print(f"check_invariant_tests: duplicate --report argument for '{name}'", file=sys.stderr)
            return 1
        report_paths[name] = path

    try:
        app_map = load_applicability_map(args.map_path)
    except ConfigError as exc:
        print(f"check_invariant_tests: {exc}", file=sys.stderr)
        return 1

    errors = evaluate_reports(app_map, report_paths)
    if errors:
        for err in errors:
            print(f"FAIL: {err}", file=sys.stderr)
        print(
            f"check_invariant_tests: FAILED ({len(errors)} problem(s)) for milestone {app_map.current_milestone}",
            file=sys.stderr,
        )
        return 1

    print(
        f"check_invariant_tests: PASSED ({len(app_map.required_tests)} required test(s) verified "
        f"for milestone {app_map.current_milestone})"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
