"""
tests/test_metrics.py — тесты Prometheus /metrics endpoint.
"""

import pytest


class TestMetricsEndpoint:
    def test_metrics_returns_prometheus_format(self, client):
        resp = client.get("/metrics")
        assert resp.status_code == 200
        assert resp.content_type.startswith("text/plain")
        body = resp.data.decode()
        assert "radar_uptime_seconds" in body
        assert "radar_sse_connections" in body

    def test_metrics_has_http_requests_metric(self, client):
        client.get("/login")
        resp = client.get("/metrics")
        body = resp.data.decode()
        assert "radar_http_requests_total" in body

    def test_metrics_no_auth_required(self, client):
        resp = client.get("/metrics")
        assert resp.status_code == 200

    def test_metrics_not_counted_as_request(self, client):
        resp = client.get("/metrics")
        body = resp.data.decode()
        assert 'endpoint="/metrics"' not in body
