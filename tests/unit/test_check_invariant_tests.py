"""Tests for tools/check_invariant_tests.py, the root conftest hook, and tests/invariants.toml."""

from __future__ import annotations

import ast
import importlib.util
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT_PATH = ROOT / "tools" / "check_invariant_tests.py"
CONFTEST_PATH = ROOT / "conftest.py"
INVARIANTS_MAP_PATH = ROOT / "tests" / "invariants.toml"
PYPROJECT_PATH = ROOT / "pyproject.toml"


def _load_checker():
    spec = importlib.util.spec_from_file_location("check_invariant_tests", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _parse_synthetic_xml(path: Path) -> ET.ElementTree:
    return ET.parse(path)  # noqa: S314 - parses synthetic XML created in tmp_path by this test file


def _write_toml(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    return path


def _make_testcase(
    classname: str,
    name: str,
    *,
    nodeid: str | None = None,
    file_attr: str | None = None,
    quarantine: str | None = "false",
    safety: str | None = "true",
    xfail: str | None = "false",
    include_properties: bool = True,
    outcome: str = "passed",
    message: str = "synthetic failure",
) -> ET.Element:
    attrs = {"classname": classname, "name": name, "time": "0.001"}
    if file_attr is not None:
        attrs["file"] = file_attr
    tc = ET.Element("testcase", attrs)
    if include_properties:
        props = ET.SubElement(tc, "properties")
        if quarantine is not None:
            ET.SubElement(props, "property", {"name": "quarantine", "value": quarantine})
        if safety is not None:
            ET.SubElement(props, "property", {"name": "safety", "value": safety})
        if xfail is not None:
            ET.SubElement(props, "property", {"name": "xfail", "value": xfail})
        if nodeid is not None:
            ET.SubElement(props, "property", {"name": "nodeid", "value": nodeid})
    if outcome == "failed":
        ET.SubElement(tc, "failure", {"message": message}).text = message
    elif outcome == "error":
        ET.SubElement(tc, "error", {"message": message}).text = message
    elif outcome == "skipped":
        ET.SubElement(tc, "skipped", {"type": "pytest.skip", "message": message}).text = message
    elif outcome == "xfailed":
        ET.SubElement(tc, "skipped", {"type": "pytest.xfail", "message": message})
    elif outcome == "xpassed":
        ET.SubElement(tc, "failure", {"message": f"[XPASS(strict)] {message}"}).text = f"[XPASS(strict)] {message}"
    elif outcome != "passed":
        raise ValueError(f"Unknown synthetic outcome: {outcome}")
    return tc


def _write_junit(
    path: Path,
    testcases: list[ET.Element],
    *,
    wrap_testsuites: bool = True,
) -> Path:
    suite = ET.Element("testsuite", {"name": "pytest", "tests": str(len(testcases))})
    for tc in testcases:
        suite.append(tc)
    root: ET.Element
    if wrap_testsuites:
        root = ET.Element("testsuites", {"name": "pytest tests"})
        root.append(suite)
    else:
        root = suite
    ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)
    return path


BASE_TOML = """
current_milestone = "M2"

[invariant.1]
required_from = "M2"
tests = [
  { id = "tests/unit/test_scope.py::test_invariant_1_family_filter[alpha]", report = "unit" },
  { id = "tests/unit/test_scope.py::test_invariant_1_family_filter[beta::gamma]", report = "unit" },
]

[invariant.3]
required_from = "M3"
tests = [
  { id = "tests/integration/test_family.py::test_invariant_3_cardinality", report = "integration" },
]

[invariant.13]
status = "not_yet_applicable"
reason = "Account deletion has no work package yet."

[invariant.17]
required_from = "M2"
tests = [
  { id = "tests/integration/test_two_phase_commit.py::test_invariant_17_lock_released_only_after_phase2_commit", report = "integration" },
]

[invariant.25]
required_from = "M2"
[invariant.25.providers.aa]
required_from = "M2"
tests = [
  { id = "tests/unit/test_gateway.py::test_invariant_25_aa_limit", report = "unit" },
]
[invariant.25.providers.bbps]
required_from = "M2"
tests = [
  { id = "tests/unit/test_gateway.py::test_invariant_25_bbps_limit", report = "unit" },
]
[invariant.25.providers.abha]
required_from = "M3"
tests = [
  { id = "tests/integration/test_abha.py::test_invariant_25_abha_limit", report = "integration" },
]

[invariant.36]
status = "review_criterion"

[crash]
required_from = "M2"
tests = [
  { id = "tests/crash_scenarios/test_scenario_a.py::test_crash_before_phase1", report = "crash" },
  { id = "tests/crash_scenarios/test_scenario_b.py::test_crash_after_phase1_before_module", report = "crash" },
  { id = "tests/crash_scenarios/test_scenario_b.py::test_crash_after_tx_a_before_provider", report = "crash" },
  { id = "tests/crash_scenarios/test_scenario_c.py::test_crash_after_provider_before_tx_b", report = "crash" },
  { id = "tests/crash_scenarios/test_scenario_c.py::test_crash_after_tx_b_before_phase2", report = "crash" },
  { id = "tests/crash_scenarios/test_scenario_d.py::test_phase2_commit_fails", report = "crash" },
  { id = "tests/crash_scenarios/test_scenario_lock.py::test_crash_after_phase2_before_release", report = "crash" },
]
"""

E2E_CASE_TOML = """
[invariant.6]
required_from = "M2"
tests = [
  { id = "tests/e2e/test_public_surface.py::test_invariant_6_public_surface", report = "e2e" },
]
"""


def _passed_case(nodeid: str) -> ET.Element:
    file_part, _, rest = nodeid.partition("::")
    parts = rest.split("::") if "[" not in rest else [rest]
    module_dotted = file_part.removesuffix(".py").replace("/", ".")
    classname = ".".join([module_dotted, *parts[:-1]])
    return _make_testcase(classname, parts[-1], nodeid=nodeid)


def _build_valid_reports(tmp_path: Path, *, include_e2e: bool = False) -> dict[str, Path]:
    unit_ids = (
        "tests/unit/test_scope.py::test_invariant_1_family_filter[alpha]",
        "tests/unit/test_scope.py::test_invariant_1_family_filter[beta::gamma]",
        "tests/unit/test_gateway.py::test_invariant_25_aa_limit",
        "tests/unit/test_gateway.py::test_invariant_25_bbps_limit",
    )
    integration_ids = (
        "tests/integration/test_two_phase_commit.py::test_invariant_17_lock_released_only_after_phase2_commit",
    )
    crash_ids = (
        "tests/crash_scenarios/test_scenario_a.py::test_crash_before_phase1",
        "tests/crash_scenarios/test_scenario_b.py::test_crash_after_phase1_before_module",
        "tests/crash_scenarios/test_scenario_b.py::test_crash_after_tx_a_before_provider",
        "tests/crash_scenarios/test_scenario_c.py::test_crash_after_provider_before_tx_b",
        "tests/crash_scenarios/test_scenario_c.py::test_crash_after_tx_b_before_phase2",
        "tests/crash_scenarios/test_scenario_d.py::test_phase2_commit_fails",
        "tests/crash_scenarios/test_scenario_lock.py::test_crash_after_phase2_before_release",
    )
    reports = {
        "unit": _write_junit(tmp_path / "unit.xml", [_passed_case(nid) for nid in unit_ids]),
        "integration": _write_junit(tmp_path / "integration.xml", [_passed_case(nid) for nid in integration_ids]),
        "crash": _write_junit(tmp_path / "crash.xml", [_passed_case(nid) for nid in crash_ids]),
    }
    if include_e2e:
        reports["e2e"] = _write_junit(
            tmp_path / "e2e.xml",
            [_passed_case("tests/e2e/test_public_surface.py::test_invariant_6_public_surface")],
        )
    return reports


def _run_gate(map_path: Path, reports: dict[str, Path]) -> subprocess.CompletedProcess[str]:
    cmd = [sys.executable, str(SCRIPT_PATH), "--map", str(map_path)]
    for name, path in reports.items():
        cmd.extend(["--report", f"{name}={path}"])
    return subprocess.run(cmd, capture_output=True, text=True, check=False)


def _output(result: subprocess.CompletedProcess[str]) -> str:
    return f"{result.stdout}\n{result.stderr}"


def test_script_uses_only_stdlib() -> None:
    tree = ast.parse(SCRIPT_PATH.read_text(encoding="utf-8"), filename=str(SCRIPT_PATH))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            imported.add(node.module.split(".")[0])
    non_stdlib = sorted(name for name in imported if name not in sys.stdlib_module_names)
    assert non_stdlib == []


def test_valid_complete_report_set_passes(tmp_path: Path) -> None:
    map_path = _write_toml(tmp_path / "invariants.toml", BASE_TOML + E2E_CASE_TOML)
    reports = _build_valid_reports(tmp_path, include_e2e=True)
    result = _run_gate(map_path, reports)
    assert result.returncode == 0, _output(result)


def test_missing_required_test_fails_and_names_test(tmp_path: Path) -> None:
    map_path = _write_toml(tmp_path / "invariants.toml", BASE_TOML)
    reports = _build_valid_reports(tmp_path)
    _write_junit(reports["integration"], [])
    result = _run_gate(map_path, reports)
    assert result.returncode != 0
    assert "test_invariant_17_lock_released_only_after_phase2_commit" in _output(result)


def test_missing_single_crash_case_fails_while_others_pass(tmp_path: Path) -> None:
    map_path = _write_toml(tmp_path / "invariants.toml", BASE_TOML)
    reports = _build_valid_reports(tmp_path)
    tree = _parse_synthetic_xml(reports["crash"])
    suite = tree.getroot().find("testsuite")
    assert suite is not None
    target = "test_crash_after_tx_b_before_phase2"
    removed = [tc for tc in list(suite) if tc.attrib["name"] == target]
    assert len(removed) == 1
    suite.remove(removed[0])
    tree.write(reports["crash"], encoding="utf-8", xml_declaration=True)

    result = _run_gate(map_path, reports)
    assert result.returncode != 0
    assert f"tests/crash_scenarios/test_scenario_c.py::{target}" in _output(result)


@pytest.mark.parametrize(
    ("outcome", "expected_word"),
    [
        ("failed", "fail"),
        ("skipped", "skip"),
        ("xfailed", "xfail"),
        ("xpassed", "xpass"),
        ("error", "error"),
    ],
)
def test_non_passing_outcome_fails_and_names_test(tmp_path: Path, outcome: str, expected_word: str) -> None:
    map_path = _write_toml(tmp_path / "invariants.toml", BASE_TOML)
    reports = _build_valid_reports(tmp_path)
    target_id = "tests/integration/test_two_phase_commit.py::test_invariant_17_lock_released_only_after_phase2_commit"
    _write_junit(
        reports["integration"],
        [
            _make_testcase(
                "tests.integration.test_two_phase_commit",
                "test_invariant_17_lock_released_only_after_phase2_commit",
                nodeid=target_id,
                outcome=outcome,
                xfail="true" if outcome in {"xfailed", "xpassed"} else "false",
            )
        ],
    )
    result = _run_gate(map_path, reports)
    assert result.returncode != 0
    out = _output(result).lower()
    assert target_id.lower() in out
    assert expected_word in out


def test_passing_test_with_xfail_marker_property_fails(tmp_path: Path) -> None:
    map_path = _write_toml(tmp_path / "invariants.toml", BASE_TOML)
    reports = _build_valid_reports(tmp_path)
    target_id = "tests/integration/test_two_phase_commit.py::test_invariant_17_lock_released_only_after_phase2_commit"
    _write_junit(
        reports["integration"],
        [
            _make_testcase(
                "tests.integration.test_two_phase_commit",
                "test_invariant_17_lock_released_only_after_phase2_commit",
                nodeid=target_id,
                outcome="passed",
                xfail="true",
            )
        ],
    )
    result = _run_gate(map_path, reports)
    assert result.returncode != 0
    out = _output(result).lower()
    assert target_id.lower() in out
    assert "xfail" in out


def test_quarantined_required_test_fails_even_when_passing(tmp_path: Path) -> None:
    map_path = _write_toml(tmp_path / "invariants.toml", BASE_TOML)
    reports = _build_valid_reports(tmp_path)
    target_id = "tests/integration/test_two_phase_commit.py::test_invariant_17_lock_released_only_after_phase2_commit"
    _write_junit(
        reports["integration"],
        [
            _make_testcase(
                "tests.integration.test_two_phase_commit",
                "test_invariant_17_lock_released_only_after_phase2_commit",
                nodeid=target_id,
                quarantine="true",
            )
        ],
    )
    result = _run_gate(map_path, reports)
    assert result.returncode != 0
    out = _output(result).lower()
    assert target_id.lower() in out
    assert "quarantin" in out


def test_quarantined_unrelated_test_is_allowed(tmp_path: Path) -> None:
    map_path = _write_toml(tmp_path / "invariants.toml", BASE_TOML)
    reports = _build_valid_reports(tmp_path)
    tree = _parse_synthetic_xml(reports["unit"])
    suite = tree.getroot().find("testsuite")
    assert suite is not None
    suite.append(
        _make_testcase(
            "tests.unit.test_other",
            "test_flaky_helper",
            nodeid="tests/unit/test_other.py::test_flaky_helper",
            quarantine="true",
            safety="false",
        )
    )
    tree.write(reports["unit"], encoding="utf-8", xml_declaration=True)
    result = _run_gate(map_path, reports)
    assert result.returncode == 0, _output(result)


def test_duplicate_test_with_conflicting_outcomes_same_report_fails(tmp_path: Path) -> None:
    map_path = _write_toml(tmp_path / "invariants.toml", BASE_TOML)
    reports = _build_valid_reports(tmp_path)
    target_id = "tests/integration/test_two_phase_commit.py::test_invariant_17_lock_released_only_after_phase2_commit"
    _write_junit(
        reports["integration"],
        [
            _make_testcase(
                "tests.integration.test_two_phase_commit",
                "test_invariant_17_lock_released_only_after_phase2_commit",
                nodeid=target_id,
                outcome="failed",
            ),
            _make_testcase(
                "tests.integration.test_two_phase_commit",
                "test_invariant_17_lock_released_only_after_phase2_commit",
                nodeid=target_id,
                outcome="passed",
            ),
        ],
    )
    result = _run_gate(map_path, reports)
    assert result.returncode != 0
    out = _output(result).lower()
    assert target_id.lower() in out
    assert "conflict" in out or "duplicate" in out


def test_duplicate_test_with_conflicting_outcomes_across_reports_fails(tmp_path: Path) -> None:
    map_path = _write_toml(tmp_path / "invariants.toml", BASE_TOML)
    reports = _build_valid_reports(tmp_path)
    target_id = "tests/integration/test_two_phase_commit.py::test_invariant_17_lock_released_only_after_phase2_commit"
    tree = _parse_synthetic_xml(reports["unit"])
    suite = tree.getroot().find("testsuite")
    assert suite is not None
    suite.append(
        _make_testcase(
            "tests.integration.test_two_phase_commit",
            "test_invariant_17_lock_released_only_after_phase2_commit",
            nodeid=target_id,
            outcome="skipped",
        )
    )
    tree.write(reports["unit"], encoding="utf-8", xml_declaration=True)
    result = _run_gate(map_path, reports)
    assert result.returncode != 0
    out = _output(result).lower()
    assert target_id.lower() in out
    assert "conflict" in out or "duplicate" in out


def test_missing_required_report_arg_fails(tmp_path: Path) -> None:
    map_path = _write_toml(tmp_path / "invariants.toml", BASE_TOML)
    reports = _build_valid_reports(tmp_path)
    del reports["crash"]
    result = _run_gate(map_path, reports)
    assert result.returncode != 0
    assert "crash" in _output(result).lower()


def test_missing_report_file_on_disk_fails(tmp_path: Path) -> None:
    map_path = _write_toml(tmp_path / "invariants.toml", BASE_TOML)
    reports = _build_valid_reports(tmp_path)
    reports["crash"] = tmp_path / "does_not_exist.xml"
    result = _run_gate(map_path, reports)
    assert result.returncode != 0
    assert "crash" in _output(result).lower()


@pytest.mark.parametrize("missing_prop", ["all", "quarantine", "safety", "xfail"])
def test_report_missing_marker_properties_fails(tmp_path: Path, missing_prop: str) -> None:
    map_path = _write_toml(tmp_path / "invariants.toml", BASE_TOML)
    reports = _build_valid_reports(tmp_path)
    target_id = "tests/integration/test_two_phase_commit.py::test_invariant_17_lock_released_only_after_phase2_commit"
    tc = _make_testcase(
        "tests.integration.test_two_phase_commit",
        "test_invariant_17_lock_released_only_after_phase2_commit",
        nodeid=target_id,
        include_properties=(missing_prop != "all"),
        quarantine=None if missing_prop == "quarantine" else "false",
        safety=None if missing_prop == "safety" else "true",
        xfail=None if missing_prop == "xfail" else "false",
    )
    _write_junit(reports["integration"], [tc])
    result = _run_gate(map_path, reports)
    assert result.returncode != 0
    out = _output(result).lower()
    assert "propert" in out
    if missing_prop != "all":
        assert missing_prop in out


def test_required_invariant_with_no_test_ids_fails(tmp_path: Path) -> None:
    empty_inv_toml = BASE_TOML + '\n[invariant.18]\nrequired_from = "M2"\ntests = []\n'
    map_path = _write_toml(tmp_path / "invariants.toml", empty_inv_toml)
    reports = _build_valid_reports(tmp_path)
    result = _run_gate(map_path, reports)
    assert result.returncode != 0
    out = _output(result).lower()
    assert "invariant.18" in out or "invariant 18" in out
    assert "no test" in out


def test_required_provider_with_no_test_ids_fails(tmp_path: Path) -> None:
    toml_text = BASE_TOML.replace(
        '{ id = "tests/unit/test_gateway.py::test_invariant_25_bbps_limit", report = "unit" },',
        "",
    )
    map_path = _write_toml(tmp_path / "invariants.toml", toml_text)
    reports = _build_valid_reports(tmp_path)
    result = _run_gate(map_path, reports)
    assert result.returncode != 0
    out = _output(result).lower()
    assert "25" in out
    assert "bbps" in out


def test_wrong_report_assignment_fails(tmp_path: Path) -> None:
    map_path = _write_toml(tmp_path / "invariants.toml", BASE_TOML)
    reports = _build_valid_reports(tmp_path)
    target_id = "tests/integration/test_two_phase_commit.py::test_invariant_17_lock_released_only_after_phase2_commit"
    # Move invariant 17 from integration.xml to unit.xml
    _write_junit(reports["integration"], [])
    tree = _parse_synthetic_xml(reports["unit"])
    suite = tree.getroot().find("testsuite")
    assert suite is not None
    suite.append(
        _make_testcase(
            "tests.integration.test_two_phase_commit",
            "test_invariant_17_lock_released_only_after_phase2_commit",
            nodeid=target_id,
        )
    )
    tree.write(reports["unit"], encoding="utf-8", xml_declaration=True)

    result = _run_gate(map_path, reports)
    assert result.returncode != 0
    out = _output(result)
    assert target_id in out
    assert "integration" in out
    assert "unit" in out


def test_parameterized_test_id_requires_exact_parameter(tmp_path: Path) -> None:
    map_path = _write_toml(tmp_path / "invariants.toml", BASE_TOML)
    reports = _build_valid_reports(tmp_path)
    # Remove beta::gamma while alpha still passes
    tree = _parse_synthetic_xml(reports["unit"])
    suite = tree.getroot().find("testsuite")
    assert suite is not None
    for tc in list(suite):
        if tc.attrib["name"] == "test_invariant_1_family_filter[beta::gamma]":
            suite.remove(tc)
    tree.write(reports["unit"], encoding="utf-8", xml_declaration=True)

    result = _run_gate(map_path, reports)
    assert result.returncode != 0
    assert "tests/unit/test_scope.py::test_invariant_1_family_filter[beta::gamma]" in _output(result)


def test_handcrafted_xml_without_nodeid_property_matches_exact_classname_and_name(tmp_path: Path) -> None:
    map_path = _write_toml(tmp_path / "invariants.toml", BASE_TOML)
    reports = _build_valid_reports(tmp_path)
    # Strip nodeid property from integration report; keep quarantine/safety/xfail
    _write_junit(
        reports["integration"],
        [
            _make_testcase(
                "tests.integration.test_two_phase_commit",
                "test_invariant_17_lock_released_only_after_phase2_commit",
                nodeid=None,
            )
        ],
    )
    assert _run_gate(map_path, reports).returncode == 0

    # Wrong classname must fail even with identical function name
    _write_junit(
        reports["integration"],
        [
            _make_testcase(
                "tests.unit.test_other",
                "test_invariant_17_lock_released_only_after_phase2_commit",
                nodeid=None,
            )
        ],
    )
    bad = _run_gate(map_path, reports)
    assert bad.returncode != 0
    assert "test_invariant_17_lock_released_only_after_phase2_commit" in _output(bad)


def test_milestone_applicability_m2_vs_m3(tmp_path: Path) -> None:
    # At M2, invariant 3 and provider abha (M3) are not required.
    m2_map = _write_toml(tmp_path / "m2.toml", BASE_TOML)
    reports = _build_valid_reports(tmp_path)
    assert _run_gate(m2_map, reports).returncode == 0

    # At M3, invariant 3 and provider abha become required and fail when missing.
    m3_map = _write_toml(
        tmp_path / "m3.toml", BASE_TOML.replace('current_milestone = "M2"', 'current_milestone = "M3"')
    )
    result = _run_gate(m3_map, reports)
    assert result.returncode != 0
    out = _output(result)
    assert "test_invariant_3_cardinality" in out
    assert "test_invariant_25_abha_limit" in out


def test_malformed_xml_report_fails(tmp_path: Path) -> None:
    map_path = _write_toml(tmp_path / "invariants.toml", BASE_TOML)
    reports = _build_valid_reports(tmp_path)
    reports["crash"].write_text("<testsuite><unclosed>", encoding="utf-8")
    result = _run_gate(map_path, reports)
    assert result.returncode != 0
    assert "crash" in _output(result).lower()


def test_unexpected_xml_root_tag_fails(tmp_path: Path) -> None:
    map_path = _write_toml(tmp_path / "invariants.toml", BASE_TOML)
    reports = _build_valid_reports(tmp_path)
    reports["crash"].write_text("<notjunit></notjunit>", encoding="utf-8")
    result = _run_gate(map_path, reports)
    assert result.returncode != 0
    assert "crash" in _output(result).lower()


def test_invalid_not_yet_applicable_without_reason_fails(tmp_path: Path) -> None:
    bad_toml = """
current_milestone = "M2"
[invariant.13]
status = "not_yet_applicable"
[crash]
required_from = "M2"
tests = [{ id = "tests/crash_scenarios/test_a.py::test_a", report = "crash" }]
"""
    map_path = _write_toml(tmp_path / "bad.toml", bad_toml)
    crash_xml = _write_junit(
        tmp_path / "crash.xml",
        [_make_testcase("tests.crash_scenarios.test_a", "test_a", nodeid="tests/crash_scenarios/test_a.py::test_a")],
    )
    result = _run_gate(map_path, {"crash": crash_xml})
    assert result.returncode != 0
    assert "reason" in _output(result).lower()


def test_end_to_end_with_real_pytest_and_root_conftest(tmp_path: Path) -> None:
    """Run pytest against a synthetic project using the repo's real conftest.py and pytest config."""
    project = tmp_path / "synthetic"
    (project / "tests" / "unit").mkdir(parents=True)
    shutil.copy(CONFTEST_PATH, project / "conftest.py")

    pyproject_data = tomllib.loads(PYPROJECT_PATH.read_text(encoding="utf-8"))
    pytest_opts = pyproject_data["tool"]["pytest"]["ini_options"]
    assert pytest_opts.get("xfail_strict") is True

    marker_lines = ",\n".join(f'  "{m}"' for m in pytest_opts["markers"])
    (project / "pyproject.toml").write_text(
        "[tool.pytest.ini_options]\n"
        'testpaths = ["tests"]\n'
        'addopts = ["--strict-markers", "--strict-config"]\n'
        "xfail_strict = true\n"
        f"markers = [\n{marker_lines},\n]\n",
        encoding="utf-8",
    )
    (project / "tests" / "unit" / "test_synth.py").write_text(
        "import pytest\n\n"
        "@pytest.mark.safety\n"
        '@pytest.mark.parametrize("case", ["one", "two"])\n'
        "def test_invariant_1_synth(case):\n"
        "    assert case in {'one', 'two'}\n\n"
        "class TestSynthGroup:\n"
        "    @pytest.mark.safety\n"
        "    def test_invariant_2_class_case(self):\n"
        "        assert True\n",
        encoding="utf-8",
    )

    xml_path = tmp_path / "pytest_unit.xml"
    run_pytest = subprocess.run(
        [sys.executable, "-m", "pytest", "tests/unit", f"--junitxml={xml_path}"],
        cwd=project,
        capture_output=True,
        text=True,
        check=False,
    )
    assert run_pytest.returncode == 0, _output(run_pytest)

    synth_map = _write_toml(
        tmp_path / "synth_invariants.toml",
        """
current_milestone = "M2"

[invariant.1]
required_from = "M2"
tests = [
  { id = "tests/unit/test_synth.py::test_invariant_1_synth[one]", report = "unit" },
  { id = "tests/unit/test_synth.py::test_invariant_1_synth[two]", report = "unit" },
]

[invariant.2]
required_from = "M2"
tests = [
  { id = "tests/unit/test_synth.py::TestSynthGroup::test_invariant_2_class_case", report = "unit" },
]

[crash]
status = "not_yet_applicable"
reason = "Synthetic unit-only end-to-end test."
""",
    )
    gate_ok = _run_gate(synth_map, {"unit": xml_path})
    assert gate_ok.returncode == 0, _output(gate_ok)

    # Now add strict xpass, xfail, skip, and quarantine to the synthetic suite and confirm each is caught.
    (project / "tests" / "unit" / "test_synth.py").write_text(
        "import pytest\n\n"
        "@pytest.mark.xfail(reason='unexpected pass')\n"
        "def test_invariant_1_synth_xpass():\n"
        "    assert True\n\n"
        "@pytest.mark.xfail(reason='known failure')\n"
        "def test_invariant_1_synth_xfail():\n"
        "    assert False\n\n"
        "@pytest.mark.skip(reason='skipped')\n"
        "def test_invariant_1_synth_skip():\n"
        "    assert True\n\n"
        "@pytest.mark.quarantine(reason='issue #999')\n"
        "def test_invariant_1_synth_quarantined():\n"
        "    assert True\n",
        encoding="utf-8",
    )
    bad_xml = tmp_path / "pytest_bad.xml"
    bad_pytest = subprocess.run(
        [sys.executable, "-m", "pytest", "tests/unit", f"--junitxml={bad_xml}"],
        cwd=project,
        capture_output=True,
        text=True,
        check=False,
    )
    assert bad_pytest.returncode != 0  # xfail_strict turns unexpected pass into failure

    bad_map = _write_toml(
        tmp_path / "bad_synth_invariants.toml",
        """
current_milestone = "M2"

[invariant.1]
required_from = "M2"
tests = [
  { id = "tests/unit/test_synth.py::test_invariant_1_synth_xpass", report = "unit" },
  { id = "tests/unit/test_synth.py::test_invariant_1_synth_xfail", report = "unit" },
  { id = "tests/unit/test_synth.py::test_invariant_1_synth_skip", report = "unit" },
  { id = "tests/unit/test_synth.py::test_invariant_1_synth_quarantined", report = "unit" },
]

[crash]
status = "not_yet_applicable"
reason = "Synthetic unit-only end-to-end test."
""",
    )
    gate_bad = _run_gate(bad_map, {"unit": bad_xml})
    assert gate_bad.returncode != 0
    lines = _output(gate_bad).lower().splitlines()
    for test_name, reason in (
        ("test_invariant_1_synth_xpass", "xpass"),
        ("test_invariant_1_synth_xfail", "xfail"),
        ("test_invariant_1_synth_skip", "skip"),
        ("test_invariant_1_synth_quarantined", "quarantin"),
    ):
        assert any(test_name in line and reason in line for line in lines), f"missing {test_name}/{reason} in {lines}"

    # Removing conftest.py must fail the gate for missing marker properties.
    (project / "conftest.py").unlink()
    no_hook_xml = tmp_path / "pytest_no_hook.xml"
    subprocess.run(
        [sys.executable, "-m", "pytest", "tests/unit", f"--junitxml={no_hook_xml}"],
        cwd=project,
        capture_output=True,
        text=True,
        check=False,
    )
    gate_no_hook = _run_gate(bad_map, {"unit": no_hook_xml})
    assert gate_no_hook.returncode != 0
    assert "propert" in _output(gate_no_hook).lower()


def test_duplicate_marker_property_cannot_override_quarantine(tmp_path: Path) -> None:
    map_path = _write_toml(tmp_path / "invariants.toml", BASE_TOML)
    reports = _build_valid_reports(tmp_path)
    target_id = "tests/integration/test_two_phase_commit.py::test_invariant_17_lock_released_only_after_phase2_commit"
    tc = _make_testcase(
        "tests.integration.test_two_phase_commit",
        "test_invariant_17_lock_released_only_after_phase2_commit",
        nodeid=target_id,
        quarantine="true",
    )
    props = tc.find("properties")
    assert props is not None
    ET.SubElement(props, "property", {"name": "quarantine", "value": "false"})
    _write_junit(reports["integration"], [tc])
    result = _run_gate(map_path, reports)
    assert result.returncode != 0
    assert "duplicate marker properties" in _output(result).lower()


def test_required_parent_with_only_future_providers_fails(tmp_path: Path) -> None:
    toml_text = (
        BASE_TOML
        + """
[invariant.26]
required_from = "M2"
[invariant.26.providers.abha]
required_from = "M3"
tests = [{ id = "tests/integration/test_abha.py::test_invariant_26_abha", report = "integration" }]
"""
    )
    map_path = _write_toml(tmp_path / "future_only.toml", toml_text)
    reports = _build_valid_reports(tmp_path)
    result = _run_gate(map_path, reports)
    assert result.returncode != 0
    out = _output(result).lower()
    assert "invariant.26" in out
    assert "no active" in out


def test_cross_report_conflict_with_mixed_nodeid_presence_fails(tmp_path: Path) -> None:
    map_path = _write_toml(tmp_path / "invariants.toml", BASE_TOML)
    reports = _build_valid_reports(tmp_path)
    tree = _parse_synthetic_xml(reports["unit"])
    suite = tree.getroot().find("testsuite")
    assert suite is not None
    suite.append(
        _make_testcase(
            "tests.integration.test_two_phase_commit",
            "test_invariant_17_lock_released_only_after_phase2_commit",
            nodeid=None,
            outcome="passed",
            xfail="true",
        )
    )
    tree.write(reports["unit"], encoding="utf-8", xml_declaration=True)
    result = _run_gate(map_path, reports)
    assert result.returncode != 0
    assert "conflict" in _output(result).lower()


def test_quarantined_crash_test_without_nodeid_property_fails(tmp_path: Path) -> None:
    map_path = _write_toml(tmp_path / "invariants.toml", BASE_TOML)
    reports = _build_valid_reports(tmp_path)
    tree = _parse_synthetic_xml(reports["crash"])
    suite = tree.getroot().find("testsuite")
    assert suite is not None
    suite.append(
        _make_testcase(
            "tests.crash_scenarios.test_extra",
            "test_extra_crash_case",
            nodeid=None,
            quarantine="true",
        )
    )
    tree.write(reports["crash"], encoding="utf-8", xml_declaration=True)
    result = _run_gate(map_path, reports)
    assert result.returncode != 0
    out = _output(result).lower()
    assert "test_extra_crash_case" in out
    assert "quarantin" in out


def test_future_milestone_invalid_test_entry_fails_validation(tmp_path: Path) -> None:
    bad_future = BASE_TOML.replace(
        '{ id = "tests/integration/test_family.py::test_invariant_3_cardinality", report = "integration" }',
        '{ id = "invalid_node_id", report = "bogus" }',
    )
    map_path = _write_toml(tmp_path / "bad_future.toml", bad_future)
    reports = _build_valid_reports(tmp_path)
    result = _run_gate(map_path, reports)
    assert result.returncode != 0
    assert "invariant.3" in _output(result).lower()


def test_repo_invariants_toml_covers_invariants_1_to_37_and_crash() -> None:
    data = tomllib.loads(INVARIANTS_MAP_PATH.read_text(encoding="utf-8"))
    assert data["current_milestone"] == "M2"

    invariants = data["invariant"]
    assert {str(i) for i in range(1, 38)} == set(invariants.keys())

    # Milestone applicability from docs/specs/Test_Automation_Strategy.md section 3.
    for n in (1, 2, 6, 7, 8, 9, 10, 11, *range(15, 25), *range(30, 36)):
        assert invariants[str(n)]["required_from"] == "M2", f"invariant {n}"
    for n in (3, 4, 5, 12):
        assert invariants[str(n)]["required_from"] == "M3", f"invariant {n}"
    for n in (13, 14):
        assert invariants[str(n)]["status"] == "not_yet_applicable", f"invariant {n}"
        assert invariants[str(n)]["reason"].strip()
    for n in (25, 26, 27, 28):
        assert invariants[str(n)]["required_from"] == "M2"
        providers = invariants[str(n)]["providers"]
        assert providers["aa"]["required_from"] == "M2"
        assert providers["bbps"]["required_from"] == "M2"
        assert providers["abha"]["required_from"] == "M3"
    assert invariants["29"]["required_from"] == "M2"
    scopes = invariants["29"]["scopes"]
    assert scopes["finance"]["required_from"] == "M2"
    assert scopes["health"]["required_from"] == "M3"
    for n in (36, 37):
        assert invariants[str(n)]["status"] == "review_criterion", f"invariant {n}"

    assert invariants["17"]["tests"] == [
        {
            "id": "tests/integration/test_two_phase_commit.py::test_invariant_17_lock_released_only_after_phase2_commit",
            "report": "integration",
        }
    ]

    crash = data["crash"]
    assert crash["required_from"] == "M2"
    expected_crash = [
        {
            "id": "tests/crash_scenarios/test_scenario_a.py::test_crash_before_phase1",
            "report": "crash",
        },
        {
            "id": "tests/crash_scenarios/test_scenario_b.py::test_crash_after_phase1_before_module",
            "report": "crash",
        },
        {
            "id": "tests/crash_scenarios/test_scenario_b.py::test_crash_after_tx_a_before_provider",
            "report": "crash",
        },
        {
            "id": "tests/crash_scenarios/test_scenario_c.py::test_crash_after_provider_before_tx_b",
            "report": "crash",
        },
        {
            "id": "tests/crash_scenarios/test_scenario_c.py::test_crash_after_tx_b_before_phase2",
            "report": "crash",
        },
        {
            "id": "tests/crash_scenarios/test_scenario_d.py::test_phase2_commit_fails",
            "report": "crash",
        },
        {
            "id": "tests/crash_scenarios/test_scenario_lock.py::test_crash_after_phase2_before_release",
            "report": "crash",
        },
    ]
    assert crash["tests"] == expected_crash

    # Running the checker library validator on the real map confirms it parses cleanly.
    checker = _load_checker()
    assert checker.load_applicability_map(INVARIANTS_MAP_PATH).current_milestone == "M2"
