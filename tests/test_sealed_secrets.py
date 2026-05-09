"""
tests/test_sealed_secrets.py — тесты для Sealed Secrets (фаза 5.1).

Проверяет:
  1. Структуру файлов k8s/sealed-secrets/
  2. Helm-шаблон secret.yaml корректно пропускает Secret при sealedSecret.enabled
  3. Helm-шаблон создаёт Secret при sealedSecret.enabled=false
  4. Deployment ссылается на правильный Secret в обоих режимах
  5. Скрипт seal-secrets.sh существует и корректен
  6. CI/CD workflow содержит шаги SealedSecret
  7. values.yaml содержит sealedSecret конфигурацию
  8. SealedSecret файл не содержит plaintext секретов
"""

import os
import subprocess
import textwrap

import yaml

PROJECT_ROOT = os.path.normpath(
    os.path.join(os.path.dirname(__file__), "..")
)

HELM_CHART = os.path.join(PROJECT_ROOT, "helm", "radar")
SEALED_DIR = os.path.join(PROJECT_ROOT, "k8s", "sealed-secrets")
VALUES_FILE = os.path.join(HELM_CHART, "values.yaml")
SECRET_TEMPLATE = os.path.join(HELM_CHART, "templates", "secret.yaml")
DEPLOYMENT_TEMPLATE = os.path.join(HELM_CHART, "templates", "deployment.yaml")
HELPERS_TEMPLATE = os.path.join(HELM_CHART, "templates", "_helpers.tpl")
CD_WORKFLOW = os.path.join(PROJECT_ROOT, ".github", "workflows", "cd.yml")
CI_WORKFLOW = os.path.join(PROJECT_ROOT, ".github", "workflows", "ci.yml")
SEAL_SCRIPT = os.path.join(PROJECT_ROOT, "scripts", "seal-secrets.sh")
FETCH_CERT_SCRIPT = os.path.join(PROJECT_ROOT, "scripts", "fetch-sealing-cert.sh")
CONTROLLER_YAML = os.path.join(SEALED_DIR, "controller.yaml")


def _helm_template(extra_args=None):
    cmd = [
        "helm", "template", "radar", HELM_CHART,
        "--set", "secretKey=test-secret-key-32-chars-long-enough-xxx",
        "--set", "postgres.external.host=localhost",
        "--set", "postgres.external.password=testpass",
    ]
    if extra_args:
        cmd.extend(extra_args)
    result = subprocess.run(cmd, capture_output=True, text=True, cwd=PROJECT_ROOT)
    assert result.returncode == 0, f"helm template failed: {result.stderr}"
    return list(yaml.safe_load_all(result.stdout))


def _find_resource(docs, kind, name=None):
    for doc in docs:
        if doc is None:
            continue
        if doc.get("kind") == kind:
            if name is None or doc.get("metadata", {}).get("name") == name:
                return doc
    return None


# ── 1. Структура файлов ─────────────────────────────────────────────────────


class TestDirectoryStructure:
    def test_sealed_dir_exists(self):
        assert os.path.isdir(SEALED_DIR)

    def test_controller_yaml_exists(self):
        assert os.path.isfile(CONTROLLER_YAML)

    def test_sealed_secret_file_exists(self):
        assert os.path.isfile(
            os.path.join(SEALED_DIR, "radar-secret-sealed.yaml")
        )

    def test_seal_script_exists(self):
        assert os.path.isfile(SEAL_SCRIPT)

    def test_fetch_cert_script_exists(self):
        assert os.path.isfile(FETCH_CERT_SCRIPT)

    def test_seal_script_is_executable(self):
        assert os.access(SEAL_SCRIPT, os.X_OK)

    def test_fetch_cert_script_is_executable(self):
        assert os.access(FETCH_CERT_SCRIPT, os.X_OK)


# ── 2. Controller manifest ──────────────────────────────────────────────────


class TestControllerManifest:
    def test_controller_has_namespace(self):
        docs = list(yaml.safe_load_all(open(CONTROLLER_YAML)))
        ns = _find_resource(docs, "Namespace", "sealed-secrets")
        assert ns is not None

    def test_controller_has_helm_release(self):
        docs = list(yaml.safe_load_all(open(CONTROLLER_YAML)))
        hr = _find_resource(docs, "HelmRelease")
        assert hr is not None
        assert hr["spec"]["chart"]["spec"]["chart"] == "sealed-secrets"

    def test_controller_has_helm_repo(self):
        docs = list(yaml.safe_load_all(open(CONTROLLER_YAML)))
        repo = _find_resource(docs, "HelmRepository")
        assert repo is not None
        assert "sealed-secrets" in repo["spec"]["url"]

    def test_controller_security_context(self):
        docs = list(yaml.safe_load_all(open(CONTROLLER_YAML)))
        hr = _find_resource(docs, "HelmRelease")
        sc = hr["spec"]["values"]["securityContext"]
        assert sc["runAsNonRoot"] is True
        assert sc["readOnlyRootFilesystem"] is True
        assert "ALL" in sc["capabilities"]["drop"]


# ── 3. SealedSecret file — не содержит plaintext ────────────────────────────


class TestSealedSecretFile:
    def test_no_plaintext_secrets(self):
        sealed_file = os.path.join(SEALED_DIR, "radar-secret-sealed.yaml")
        content = open(sealed_file).read()
        dangerous_patterns = [
            "SECRET_KEY=", "DATABASE_URL=", "POSTGRES_PASSWORD=",
            "REDIS_PASSWORD=", "TELEGRAM_BOT_TOKEN=",
        ]
        for pattern in dangerous_patterns:
            assert pattern not in content, (
                f"SealedSecret file contains plaintext pattern: {pattern}"
            )

    def test_is_comment_only_or_sealed(self):
        sealed_file = os.path.join(SEALED_DIR, "radar-secret-sealed.yaml")
        content = open(sealed_file).read()
        assert "encryptedData" in content or content.strip().startswith("#")


# ── 4. Helm chart — inline mode (sealedSecret.enabled=false) ────────────────


class TestHelmInlineMode:
    def test_secret_created_in_inline_mode(self):
        docs = _helm_template([
            "--set", "sealedSecret.enabled=false",
        ])
        secret = _find_resource(docs, "Secret")
        assert secret is not None, "Secret should be created in inline mode"

    def test_secret_contains_required_keys(self):
        docs = _helm_template([
            "--set", "sealedSecret.enabled=false",
        ])
        secret = _find_resource(docs, "Secret")
        data = secret.get("data", {})
        assert "SECRET_KEY" in data
        assert "DATABASE_URL" in data
        assert "POSTGRES_PASSWORD" in data

    def test_secret_name_matches_deployment_ref(self):
        docs = _helm_template([
            "--set", "sealedSecret.enabled=false",
        ])
        secret = _find_resource(docs, "Secret")
        deployment = _find_resource(docs, "Deployment")
        assert secret is not None
        assert deployment is not None

        secret_name = secret["metadata"]["name"]
        containers = deployment["spec"]["template"]["spec"]["containers"]
        env_from = containers[0].get("envFrom", [])
        secret_refs = [
            e["secretRef"]["name"]
            for e in env_from
            if "secretRef" in e
        ]
        assert secret_name in secret_refs


# ── 5. Helm chart — sealed mode (sealedSecret.enabled=true) ─────────────────


class TestHelmSealedMode:
    def test_no_secret_in_sealed_mode(self):
        docs = _helm_template([
            "--set", "sealedSecret.enabled=true",
            "--set", "sealedSecret.name=radar-secret",
        ])
        secret = _find_resource(docs, "Secret")
        assert secret is None, "Secret should NOT be created in sealed mode"

    def test_deployment_references_sealed_secret_name(self):
        docs = _helm_template([
            "--set", "sealedSecret.enabled=true",
            "--set", "sealedSecret.name=radar-secret",
        ])
        deployment = _find_resource(docs, "Deployment")
        assert deployment is not None
        containers = deployment["spec"]["template"]["spec"]["containers"]
        env_from = containers[0].get("envFrom", [])
        secret_refs = [
            e["secretRef"]["name"]
            for e in env_from
            if "secretRef" in e
        ]
        assert "radar-secret" in secret_refs

    def test_deployment_no_checksum_secret_annotation(self):
        docs = _helm_template([
            "--set", "sealedSecret.enabled=true",
            "--set", "sealedSecret.name=radar-secret",
        ])
        deployment = _find_resource(docs, "Deployment")
        annotations = deployment["spec"]["template"]["metadata"]["annotations"]
        assert "checksum/secret" not in annotations, (
            "checksum/secret should not be present in sealed mode"
        )


# ── 6. values.yaml содержит sealedSecret ────────────────────────────────────


class TestValuesSealedConfig:
    def test_sealed_secret_config_exists(self):
        with open(VALUES_FILE) as f:
            values = yaml.safe_load(f)
        assert "sealedSecret" in values

    def test_sealed_secret_default_disabled(self):
        with open(VALUES_FILE) as f:
            values = yaml.safe_load(f)
        assert values["sealedSecret"]["enabled"] is False

    def test_sealed_secret_has_name(self):
        with open(VALUES_FILE) as f:
            values = yaml.safe_load(f)
        assert "name" in values["sealedSecret"]
        assert values["sealedSecret"]["name"] == "radar-secret"

    def test_sealed_secret_config_has_docs(self):
        with open(VALUES_FILE) as f:
            content = f.read()
        assert "sealedSecret" in content
        assert "Sealed Secrets" in content or "SealedSecret" in content


# ── 7. helpers.tpl содержит appSecretName ────────────────────────────────────


class TestHelpersTemplate:
    def test_app_secret_name_helper(self):
        with open(HELPERS_TEMPLATE) as f:
            content = f.read()
        assert 'define "radar.appSecretName"' in content

    def test_helper_references_sealed_config(self):
        with open(HELPERS_TEMPLATE) as f:
            content = f.read()
        assert "sealedSecret.enabled" in content


# ── 8. CD workflow поддерживает SealedSecrets ────────────────────────────────


class TestCDWorkflow:
    def test_cd_has_sealed_secret_apply_step(self):
        with open(CD_WORKFLOW) as f:
            content = f.read()
        assert "SealedSecret" in content or "sealed-secret" in content

    def test_cd_has_sealed_mode_detection(self):
        with open(CD_WORKFLOW) as f:
            content = f.read()
        assert "sealed" in content.lower()
        assert "Detect sealed-secret" in content or "detect" in content.lower()

    def test_cd_has_both_deploy_modes(self):
        with open(CD_WORKFLOW) as f:
            content = f.read()
        assert "SealedSecret mode" in content or "sealed" in content.lower()
        assert "inline secrets" in content or "inline" in content.lower()

    def test_cd_sealed_deploy_uses_flag(self):
        with open(CD_WORKFLOW) as f:
            content = f.read()
        assert "sealedSecret.enabled=true" in content


# ── 9. CI workflow — валидация SealedSecrets ─────────────────────────────────


class TestCIWorkflow:
    def test_ci_has_helm_lint(self):
        with open(CI_WORKFLOW) as f:
            content = f.read()
        assert "helm lint" in content or "Helm lint" in content

    def test_ci_has_sealed_validation(self):
        with open(CI_WORKFLOW) as f:
            content = f.read()
        assert "SealedSecret" in content or "sealed-secret" in content.lower()

    def test_ci_verifies_no_secret_in_sealed_mode(self):
        with open(CI_WORKFLOW) as f:
            content = f.read()
        assert "sealed-secret mode" in content or "sealed mode" in content


# ── 10. seal-secrets.sh скрипт ──────────────────────────────────────────────


class TestSealScript:
    def test_script_references_kubeseal(self):
        with open(SEAL_SCRIPT) as f:
            content = f.read()
        assert "kubeseal" in content

    def test_script_handles_all_secret_keys(self):
        with open(SEAL_SCRIPT) as f:
            content = f.read()
        required_keys = [
            "SECRET_KEY",
            "POSTGRES_PASSWORD",
            "DATABASE_URL",
        ]
        for key in required_keys:
            assert key in content, f"Script missing key: {key}"

    def test_script_has_namespace_flag(self):
        with open(SEAL_SCRIPT) as f:
            content = f.read()
        assert "--namespace" in content

    def test_script_has_scope_flag(self):
        with open(SEAL_SCRIPT) as f:
            content = f.read()
        assert "--scope" in content

    def test_script_has_dry_run(self):
        with open(SEAL_SCRIPT) as f:
            content = f.read()
        assert "--dry-run" in content

    def test_script_output_to_sealed_dir(self):
        with open(SEAL_SCRIPT) as f:
            content = f.read()
        assert "k8s/sealed-secrets" in content or "SEALED_DIR" in content


# ── 11. fetch-sealing-cert.sh ───────────────────────────────────────────────


class TestFetchCertScript:
    def test_script_references_kubeseal(self):
        with open(FETCH_CERT_SCRIPT) as f:
            content = f.read()
        assert "kubeseal" in content

    def test_script_uses_fetch_cert(self):
        with open(FETCH_CERT_SCRIPT) as f:
            content = f.read()
        assert "--fetch-cert" in content


# ── 12. Интеграция — .gitignore не блокирует sealed secrets ─────────────────


class TestGitignoreIntegration:
    def test_sealed_secrets_not_gitignored(self):
        gitignore = os.path.join(PROJECT_ROOT, ".gitignore")
        with open(gitignore) as f:
            content = f.read()
        lines = content.splitlines()
        for line in lines:
            stripped = line.strip()
            if stripped.startswith("#") or not stripped:
                continue
            assert "sealed-secrets/" not in stripped or stripped.startswith("#"), (
                f"sealed-secrets/ should not be in .gitignore: {stripped}"
            )

    def test_sealed_secrets_yaml_not_gitignored(self):
        gitignore = os.path.join(PROJECT_ROOT, ".gitignore")
        with open(gitignore) as f:
            content = f.read()
        assert "radar-secret-sealed.yaml" not in content
