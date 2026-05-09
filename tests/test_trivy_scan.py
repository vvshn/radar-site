"""
tests/test_trivy_scan.py — тесты Trivy-сканирования образов в CI (фаза 5.4).

Проверяет:
  1. CI workflow содержит Trivy-задачу с правильными параметрами
  2. CD pipeline: build → trivy-scan → push (scan блокирует push)
  3. CD pipeline: trivy-scan использует exit-code: 1 (блокирующий)
  4. .trivyignore.yaml существует и корректен
  5. Dockerfile следует best practices для уменьшения CVE
"""

import os

import yaml

PROJECT_ROOT = os.path.normpath(
    os.path.join(os.path.dirname(__file__), "..")
)
CI_WORKFLOW = os.path.join(PROJECT_ROOT, ".github", "workflows", "ci.yml")
CD_WORKFLOW = os.path.join(PROJECT_ROOT, ".github", "workflows", "cd.yml")
TRIVYIGNORE = os.path.join(PROJECT_ROOT, ".trivyignore.yaml")
DOCKERFILE = os.path.join(PROJECT_ROOT, "Dockerfile")


def _parse_workflow(path):
    with open(path) as f:
        return yaml.safe_load(f)


# ── 1. CI workflow — Trivy scan job ──────────────────────────────────────────


class TestCITrivyScan:
    def test_ci_has_trivy_job(self):
        wf = _parse_workflow(CI_WORKFLOW)
        assert "trivy-image-scan" in wf["jobs"]

    def test_ci_trivy_uses_correct_action(self):
        wf = _parse_workflow(CI_WORKFLOW)
        steps = wf["jobs"]["trivy-image-scan"]["steps"]
        trivy_steps = [s for s in steps if "trivy-action" in s.get("uses", "")]
        assert len(trivy_steps) >= 1

    def test_ci_trivy_scans_critical_and_high(self):
        wf = _parse_workflow(CI_WORKFLOW)
        steps = wf["jobs"]["trivy-image-scan"]["steps"]
        for step in steps:
            uses = step.get("uses", "")
            if "trivy-action" in uses:
                with_values = step.get("with", {})
                if "image-ref" in with_values:
                    assert "CRITICAL" in with_values.get("severity", "")
                    assert "HIGH" in with_values.get("severity", "")

    def test_ci_trivy_blocks_on_vulnerabilities(self):
        wf = _parse_workflow(CI_WORKFLOW)
        steps = wf["jobs"]["trivy-image-scan"]["steps"]
        for step in steps:
            uses = step.get("uses", "")
            if "trivy-action" in uses:
                with_values = step.get("with", {})
                if "image-ref" in with_values:
                    assert with_values.get("exit-code") == "1"

    def test_ci_trivy_ignores_unfixed(self):
        wf = _parse_workflow(CI_WORKFLOW)
        steps = wf["jobs"]["trivy-image-scan"]["steps"]
        for step in steps:
            uses = step.get("uses", "")
            if "trivy-action" in uses:
                with_values = step.get("with", {})
                if "image-ref" in with_values:
                    assert with_values.get("ignore-unfixed") is True

    def test_ci_trivy_has_config_scan(self):
        wf = _parse_workflow(CI_WORKFLOW)
        steps = wf["jobs"]["trivy-image-scan"]["steps"]
        config_scans = [
            s for s in steps
            if "trivy-action" in s.get("uses", "")
            and s.get("with", {}).get("scan-type") == "config"
        ]
        assert len(config_scans) >= 1

    def test_ci_builds_image_for_scanning(self):
        wf = _parse_workflow(CI_WORKFLOW)
        steps = wf["jobs"]["trivy-image-scan"]["steps"]
        build_steps = [
            s for s in steps
            if "build-push-action" in s.get("uses", "")
        ]
        assert len(build_steps) >= 1

    def test_ci_has_security_events_permission(self):
        wf = _parse_workflow(CI_WORKFLOW)
        perms = wf.get("permissions", {})
        assert perms.get("security-events") == "write"


# ── 2. CD pipeline — build → scan → push gate ───────────────────────────────


class TestCDTrivyGate:
    def test_cd_has_build_job(self):
        wf = _parse_workflow(CD_WORKFLOW)
        assert "build" in wf["jobs"]

    def test_cd_has_trivy_scan_job(self):
        wf = _parse_workflow(CD_WORKFLOW)
        assert "trivy-scan" in wf["jobs"]

    def test_cd_has_push_job(self):
        wf = _parse_workflow(CD_WORKFLOW)
        assert "push" in wf["jobs"]

    def test_cd_trivy_depends_on_build(self):
        wf = _parse_workflow(CD_WORKFLOW)
        assert "build" in wf["jobs"]["trivy-scan"]["needs"]

    def test_cd_push_depends_on_trivy(self):
        wf = _parse_workflow(CD_WORKFLOW)
        push_needs = wf["jobs"]["push"]["needs"]
        assert "trivy-scan" in push_needs

    def test_cd_push_depends_on_build(self):
        wf = _parse_workflow(CD_WORKFLOW)
        push_needs = wf["jobs"]["push"]["needs"]
        assert "build" in push_needs

    def test_cd_deploy_depends_on_push(self):
        wf = _parse_workflow(CD_WORKFLOW)
        deploy_needs = wf["jobs"]["deploy"]["needs"]
        assert "push" in deploy_needs

    def test_cd_staging_depends_on_push(self):
        wf = _parse_workflow(CD_WORKFLOW)
        staging_needs = wf["jobs"]["deploy-staging"]["needs"]
        assert "push" in staging_needs

    def test_cd_trivy_blocks_on_vulnerabilities(self):
        wf = _parse_workflow(CD_WORKFLOW)
        steps = wf["jobs"]["trivy-scan"]["steps"]
        for step in steps:
            uses = step.get("uses", "")
            if "trivy-action" in uses:
                with_values = step.get("with", {})
                if "format" in with_values and with_values["format"] == "sarif":
                    assert with_values.get("exit-code") == "1"

    def test_cd_trivy_scans_critical_and_high(self):
        wf = _parse_workflow(CD_WORKFLOW)
        steps = wf["jobs"]["trivy-scan"]["steps"]
        for step in steps:
            uses = step.get("uses", "")
            if "trivy-action" in uses:
                with_values = step.get("with", {})
                if "format" in with_values and with_values["format"] == "sarif":
                    severity = with_values.get("severity", "")
                    assert "CRITICAL" in severity
                    assert "HIGH" in severity

    def test_cd_trivy_ignores_unfixed(self):
        wf = _parse_workflow(CD_WORKFLOW)
        steps = wf["jobs"]["trivy-scan"]["steps"]
        for step in steps:
            uses = step.get("uses", "")
            if "trivy-action" in uses:
                with_values = step.get("with", {})
                if "format" in with_values and with_values["format"] == "sarif":
                    assert with_values.get("ignore-unfixed") is True

    def test_cd_trivy_produces_sarif(self):
        wf = _parse_workflow(CD_WORKFLOW)
        steps = wf["jobs"]["trivy-scan"]["steps"]
        sarif_steps = [
            s for s in steps
            if "trivy-action" in s.get("uses", "")
            and s.get("with", {}).get("format") == "sarif"
        ]
        assert len(sarif_steps) >= 1

    def test_cd_trivy_uploads_sarif(self):
        wf = _parse_workflow(CD_WORKFLOW)
        steps = wf["jobs"]["trivy-scan"]["steps"]
        upload_steps = [
            s for s in steps
            if "codeql-action/upload-sarif" in s.get("uses", "")
        ]
        assert len(upload_steps) >= 1

    def test_cd_has_security_events_permission(self):
        wf = _parse_workflow(CD_WORKFLOW)
        perms = wf.get("permissions", {})
        assert perms.get("security-events") == "write"

    def test_cd_trivy_has_table_summary(self):
        wf = _parse_workflow(CD_WORKFLOW)
        steps = wf["jobs"]["trivy-scan"]["steps"]
        table_steps = [
            s for s in steps
            if "trivy-action" in s.get("uses", "")
            and s.get("with", {}).get("format") == "table"
        ]
        assert len(table_steps) >= 1

    def test_cd_build_does_not_push(self):
        wf = _parse_workflow(CD_WORKFLOW)
        steps = wf["jobs"]["build"]["steps"]
        for step in steps:
            uses = step.get("uses", "")
            if "build-push-action" in uses:
                assert step.get("with", {}).get("push") is False

    def test_cd_push_job_actually_pushes(self):
        wf = _parse_workflow(CD_WORKFLOW)
        steps = wf["jobs"]["push"]["steps"]
        for step in steps:
            uses = step.get("uses", "")
            if "build-push-action" in uses:
                assert step.get("with", {}).get("push") is True


# ── 3. .trivyignore.yaml ────────────────────────────────────────────────────


class TestTrivyIgnore:
    def test_trivyignore_exists(self):
        assert os.path.isfile(TRIVYIGNORE)

    def test_trivyignore_is_valid_yaml(self):
        with open(TRIVYIGNORE) as f:
            data = yaml.safe_load(f)
        assert isinstance(data, dict)

    def test_trivyignore_has_misconfigurations_section(self):
        with open(TRIVYIGNORE) as f:
            data = yaml.safe_load(f)
        assert "misconfigurations" in data or "vulnerabilities" in data


# ── 4. Dockerfile best practices ─────────────────────────────────────────────


class TestDockerfileCVEPractices:
    def test_uses_slim_base_image(self):
        with open(DOCKERFILE) as f:
            content = f.read()
        assert "slim" in content

    def test_removes_apt_lists(self):
        with open(DOCKERFILE) as f:
            content = f.read()
        assert "rm -rf /var/lib/apt/lists/*" in content

    def test_uses_no_install_recommends(self):
        with open(DOCKERFILE) as f:
            content = f.read()
        assert "--no-install-recommends" in content

    def test_uses_no_cache_dir(self):
        with open(DOCKERFILE) as f:
            content = f.read()
        assert "--no-cache-dir" in content

    def test_pinned_by_digest(self):
        with open(DOCKERFILE) as f:
            content = f.read()
        assert "sha256:" in content

    def test_runs_as_non_root(self):
        with open(DOCKERFILE) as f:
            content = f.read()
        assert "USER radar" in content

    def test_multi_stage_build(self):
        with open(DOCKERFILE) as f:
            content = f.read()
        assert "AS builder" in content
        assert "COPY --from=builder" in content


# ── 5. Pipeline DAG correctness ──────────────────────────────────────────────


class TestPipelineDAG:
    """Проверяем что CD pipeline выстроен в правильную цепь."""

    def test_build_needs_test(self):
        wf = _parse_workflow(CD_WORKFLOW)
        assert "test" in wf["jobs"]["build"]["needs"]

    def test_trivy_needs_build(self):
        wf = _parse_workflow(CD_WORKFLOW)
        assert "build" in wf["jobs"]["trivy-scan"]["needs"]

    def test_push_needs_both_build_and_trivy(self):
        wf = _parse_workflow(CD_WORKFLOW)
        needs = wf["jobs"]["push"]["needs"]
        assert set(needs) == {"build", "trivy-scan"}

    def test_no_build_and_push_job(self):
        wf = _parse_workflow(CD_WORKFLOW)
        assert "build-and-push" not in wf["jobs"]
