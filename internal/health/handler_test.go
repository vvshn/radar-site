package health

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"testing"
)

// stubPinger — заглушка для тестирования интерфейса health.Pinger.
type stubPinger struct {
	err error
}

func (s stubPinger) Ping(_ context.Context) error {
	return s.err
}

// decodeBody разбирает JSON-тело ответа в map.
func decodeBody(t *testing.T, rec *httptest.ResponseRecorder) map[string]any {
	t.Helper()
	var body map[string]any
	if err := json.NewDecoder(rec.Body).Decode(&body); err != nil {
		t.Fatalf("ошибка декодирования JSON: %v", err)
	}
	return body
}

func TestHealthz(t *testing.T) {
	h := New(nil, nil)
	mux := http.NewServeMux()
	h.Register(mux)

	req := httptest.NewRequest(http.MethodGet, "/healthz", nil)
	rec := httptest.NewRecorder()
	mux.ServeHTTP(rec, req)

	if rec.Code != http.StatusOK {
		t.Fatalf("статус: получен %d, ожидался %d", rec.Code, http.StatusOK)
	}

	body := decodeBody(t, rec)
	if body["status"] != "ok" {
		t.Errorf("тело ответа: получено %q, ожидалось %q", body["status"], "ok")
	}
}

func TestReadyz_noCheckers(t *testing.T) {
	h := New(nil, nil)
	mux := http.NewServeMux()
	h.Register(mux)

	req := httptest.NewRequest(http.MethodGet, "/readyz", nil)
	rec := httptest.NewRecorder()
	mux.ServeHTTP(rec, req)

	if rec.Code != http.StatusOK {
		t.Fatalf("статус: получен %d, ожидался %d", rec.Code, http.StatusOK)
	}
}

func TestReadyz_allHealthy(t *testing.T) {
	db := stubPinger{err: nil}
	redis := stubPinger{err: nil}
	h := New(db, redis)

	mux := http.NewServeMux()
	h.Register(mux)

	req := httptest.NewRequest(http.MethodGet, "/readyz", nil)
	rec := httptest.NewRecorder()
	mux.ServeHTTP(rec, req)

	if rec.Code != http.StatusOK {
		t.Fatalf("статус: получен %d, ожидался %d", rec.Code, http.StatusOK)
	}

	body := decodeBody(t, rec)
	checks := body["checks"].(map[string]any)

	dbCheck := checks["db"].(map[string]any)
	if dbCheck["status"] != "ok" {
		t.Errorf("проверка БД: получено %v", dbCheck)
	}
	redisCheck := checks["redis"].(map[string]any)
	if redisCheck["status"] != "ok" {
		t.Errorf("проверка Redis: получено %v", redisCheck)
	}
}

func TestReadyz_dbFails(t *testing.T) {
	db := stubPinger{err: context.DeadlineExceeded}
	redis := stubPinger{err: nil}
	h := New(db, redis)

	mux := http.NewServeMux()
	h.Register(mux)

	req := httptest.NewRequest(http.MethodGet, "/readyz", nil)
	rec := httptest.NewRecorder()
	mux.ServeHTTP(rec, req)

	if rec.Code != http.StatusServiceUnavailable {
		t.Fatalf("статус: получен %d, ожидался %d", rec.Code, http.StatusServiceUnavailable)
	}

	body := decodeBody(t, rec)

	if body["status"] != "fail" {
		t.Errorf("общий статус: получен %v, ожидался %q", body["status"], "fail")
	}
	checks := body["checks"].(map[string]any)

	dbCheck := checks["db"].(map[string]any)
	if dbCheck["status"] != "fail" {
		t.Errorf("проверка БД должна быть fail, получено %v", dbCheck)
	}
	redisCheck := checks["redis"].(map[string]any)
	if redisCheck["status"] != "ok" {
		t.Errorf("проверка Redis должна быть ok даже при ошибке БД, получено %v", redisCheck)
	}
}

func TestReadyz_dbOnly(t *testing.T) {
	db := stubPinger{err: nil}
	h := New(db, nil)

	mux := http.NewServeMux()
	h.Register(mux)

	req := httptest.NewRequest(http.MethodGet, "/readyz", nil)
	rec := httptest.NewRecorder()
	mux.ServeHTTP(rec, req)

	if rec.Code != http.StatusOK {
		t.Fatalf("статус: получен %d, ожидался %d", rec.Code, http.StatusOK)
	}

	body := decodeBody(t, rec)
	checks := body["checks"].(map[string]any)

	if _, hasRedis := checks["redis"]; hasRedis {
		t.Error("redis не должен появляться при nil")
	}
	if _, hasDB := checks["db"]; !hasDB {
		t.Error("проверка БД отсутствует")
	}
}
