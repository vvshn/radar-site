"""
tests/test_pod_security.py — тесты Pod Security Standards (фаза 5.3).

Проверяет:
  1. values.yaml: readOnlyRootFilesystem=true, runAsNonRoot, drop ALL capabilities
  2. Helm template: securityContext, podSecurityContext, tmp volume/mount
  3. ConfigMap: writable paths redirect to /tmp
  4. config.py: CERT_FILE/KEY_FILE/USERS_FILE/SECRET_KEY_FILE are env-configurable
  5. Dockerfile: CMD uses /tmp for certs, USER is non-root
"""

import os
import re
import subprocess

import yaml

PROJECT_ROOT = os.path.normpath(
    os.path.join(os.path.dirname(__file__), "..")
)
HELM_CHART = os.path.join(PROJECT_ROOT, "helm", "radar")
VALUES_FILE = os.path.join(HELM_CHART, "values.yaml")
DEPLOYMENT_TEMPLATE = os.path.join(HELM_CHART, "templates", "deployment.yaml")
CONFIGMAP_TEMPLATE = os.path.join(HELM_CHART, "templates", "configmap.yaml")
DOCKERFILE = os.path.join(PROJECT_ROOT, "Dockerfile")


def _helm_template(extra_args=None):
    cmd = [
        "helm", "template", "radar", HELM_CHART,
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


# ── 1. values.yaml — security settings ───────────────────────────────────────


class TestValuesSecurity:
    def test_read_only_root_filesystem_enabled(self):
        with open(VALUES_FILE) as f:
            values = yaml.safe_load(f)
        assert values["securityContext"]["readOnlyRootFilesystem"] is True

    def test_run_as_non_root(self):
        with open(VALUES_FILE) as f:
            values = yaml.safe_load(f)
        assert values["podSecurityContext"]["runAsNonRoot"] is True

    def test_run_as_user_non_zero(self):
        with open(VALUES_FILE) as f:
            values = yaml.safe_load(f)
        assert values["podSecurityContext"]["runAsUser"] > 0

    def test_fs_group_non_zero(self):
        with open(VALUES_FILE) as f:
            values = yaml.safe_load(f)
        assert values["podSecurityContext"]["fsGroup"] > 0

    def test_drop_all_capabilities(self):
        with open(VALUES_FILE) as f:
            values = yaml.safe_load(f)
        caps = values["securityContext"]["capabilities"]["drop"]
        assert "ALL" in caps

    def test_no_privilege_escalation(self):
        with open(VALUES_FILE) as f:
            values = yaml.safe_load(f)
        assert values["securityContext"]["allowPrivilegeEscalation"] is False

    def test_seccomp_profile_runtime_default(self):
        with open(VALUES_FILE) as f:
            values = yaml.safe_load(f)
        assert values["podSecurityContext"]["seccompProfile"]["type"] == "RuntimeDefault"

    def test_no_added_capabilities(self):
        with open(VALUES_FILE) as f:
            values = yaml.safe_load(f)
        sc = values["securityContext"]
        assert "add" not in sc.get("capabilities", {})


# ── 2. Helm template — securityContext rendered ──────────────────────────────


class TestHelmSecurityContext:
    def _get_deployment(self):
        docs = _helm_template()
        return _find_resource(docs, "Deployment")

    def test_pod_security_context_rendered(self):
        dep = self._get_deployment()
        psc = dep["spec"]["template"]["spec"]["securityContext"]
        assert psc["runAsNonRoot"] is True
        assert psc["runAsUser"] == 1000
        assert psc["runAsGroup"] == 1000
        assert psc["fsGroup"] == 1000
        assert psc["seccompProfile"]["type"] == "RuntimeDefault"

    def test_container_security_context_rendered(self):
        dep = self._get_deployment()
        container = dep["spec"]["template"]["spec"]["containers"][0]
        sc = container["securityContext"]
        assert sc["readOnlyRootFilesystem"] is True
        assert sc["allowPrivilegeEscalation"] is False
        assert "ALL" in sc["capabilities"]["drop"]

    def test_tmp_volume_exists(self):
        dep = self._get_deployment()
        volumes = dep["spec"]["template"]["spec"]["volumes"]
        tmp_vols = [v for v in volumes if v.get("name") == "tmp"]
        assert len(tmp_vols) == 1
        assert tmp_vols[0]["emptyDir"]["medium"] == "Memory"
        assert tmp_vols[0]["emptyDir"]["sizeLimit"] == "16Mi"

    def test_tmp_volume_mount_exists(self):
        dep = self._get_deployment()
        container = dep["spec"]["template"]["spec"]["containers"][0]
        mounts = container["volumeMounts"]
        tmp_mounts = [m for m in mounts if m.get("name") == "tmp"]
        assert len(tmp_mounts) == 1
        assert tmp_mounts[0]["mountPath"] == "/tmp"
        assert tmp_mounts[0]["readOnly"] is False


# ── 3. ConfigMap — writable paths → /tmp ─────────────────────────────────────


class TestConfigMapWritablePaths:
    def _get_configmap(self):
        docs = _helm_template()
        return _find_resource(docs, "ConfigMap")

    def test_users_file_points_to_tmp(self):
        cm = self._get_configmap()
        assert cm["data"]["USERS_FILE"] == "/tmp/users.json"

    def test_secret_key_file_points_to_tmp(self):
        cm = self._get_configmap()
        assert cm["data"]["SECRET_KEY_FILE"] == "/tmp/.secret_key"

    def test_cert_file_points_to_tmp(self):
        cm = self._get_configmap()
        assert cm["data"]["CERT_FILE"] == "/tmp/cert.pem"

    def test_key_file_points_to_tmp(self):
        cm = self._get_configmap()
        assert cm["data"]["KEY_FILE"] == "/tmp/key.pem"

    def test_tmpdir_points_to_tmp(self):
        cm = self._get_configmap()
        assert cm["data"]["TMPDIR"] == "/tmp"


# ── 4. config.py — env-configurable paths ────────────────────────────────────


class TestConfigPathsEnvConfigurable:
    def test_cert_file_env_configurable(self, monkeypatch):
        monkeypatch.setenv("CERT_FILE", "/custom/cert.pem")
        import importlib
        from radar import config as cfg
        importlib.reload(cfg)
        try:
            assert cfg.CERT_FILE == "/custom/cert.pem"
        finally:
            monkeypatch.delenv("CERT_FILE", raising=False)
            importlib.reload(cfg)

    def test_key_file_env_configurable(self, monkeypatch):
        monkeypatch.setenv("KEY_FILE", "/custom/key.pem")
        import importlib
        from radar import config as cfg
        importlib.reload(cfg)
        try:
            assert cfg.KEY_FILE == "/custom/key.pem"
        finally:
            monkeypatch.delenv("KEY_FILE", raising=False)
            importlib.reload(cfg)

    def test_users_file_env_configurable(self, monkeypatch):
        monkeypatch.setenv("USERS_FILE", "/custom/users.json")
        import importlib
        from radar import config as cfg
        importlib.reload(cfg)
        try:
            assert cfg.USERS_FILE == "/custom/users.json"
        finally:
            monkeypatch.delenv("USERS_FILE", raising=False)
            importlib.reload(cfg)

    def test_secret_key_file_env_configurable(self, monkeypatch):
        monkeypatch.setenv("SECRET_KEY_FILE", "/custom/.secret_key")
        import importlib
        from radar import config as cfg
        importlib.reload(cfg)
        try:
            assert cfg.SECRET_KEY_FILE == "/custom/.secret_key"
        finally:
            monkeypatch.delenv("SECRET_KEY_FILE", raising=False)
            importlib.reload(cfg)


# ── 5. Dockerfile — non-root user, /tmp certs ───────────────────────────────


class TestDockerfile:
    def test_user_is_non_root(self):
        with open(DOCKERFILE) as f:
            content = f.read()
        assert "USER radar" in content

    def test_useradd_creates_non_root(self):
        with open(DOCKERFILE) as f:
            content = f.read()
        assert "useradd -r" in content

    def test_cmd_uses_tmp_for_certs(self):
        with open(DOCKERFILE) as f:
            content = f.read()
        assert "/tmp/cert.pem" in content
        assert "/tmp/key.pem" in content

    def test_python_no_bytecode(self):
        with open(DOCKERFILE) as f:
            content = f.read()
        assert "PYTHONDONTWRITEBYTECODE=1" in content

    def test_base_image_is_pinned_by_digest(self):
        with open(DOCKERFILE) as f:
            content = f.read()
        sha_count = content.count("sha256:")
        assert sha_count >= 2, "Both FROM stages should be pinned by digest"


# ── 6. Deployment template structure ─────────────────────────────────────────


class TestDeploymentSecurityStructure:
    def test_no_privileged_containers(self):
        with open(DEPLOYMENT_TEMPLATE) as f:
            content = f.read()
        assert "privileged:" not in content or "privileged: false" in content

    def test_deployment_has_volume_template(self):
        with open(DEPLOYMENT_TEMPLATE) as f:
            content = f.read()
        assert "name: tmp" in content
        assert "emptyDir" in content

    def test_deployment_has_volume_mount(self):
        with open(DEPLOYMENT_TEMPLATE) as f:
            content = f.read()
        assert 'mountPath: /tmp' in content
