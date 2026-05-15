package sensor

import (
	"bytes"
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"sync"
	"testing"
)

// ── Моки ──────────────────────────────────────────────────────────────────────

// mockDB записывает вызовы InsertSensorData.
type mockDB struct {
	mu       sync.Mutex
	inserted []ValidatedSensor
	pumpIDs  []string
	err      error // если задана, InsertSensorData возвращает ошибку
}

func (m *mockDB) InsertSensorData(_ context.Context, pumpID string, data ValidatedSensor) error {
	m.mu.Lock()
	defer m.mu.Unlock()
	if m.err != nil {
		return m.err
	}
	m.inserted = append(m.inserted, data)
	m.pumpIDs = append(m.pumpIDs, pumpID)
	return nil
}

func (m *mockDB) lastInserted() (ValidatedSensor, bool) {
	m.mu.Lock()
	defer m.mu.Unlock()
	if len(m.inserted) == 0 {
		return ValidatedSensor{}, false
	}
	return m.inserted[len(m.inserted)-1], true
}

// mockRedis записывает вызовы PublishSSE и RingBufferAppend.
type mockRedis struct {
	mu         sync.Mutex
	published  [][]byte
	appended   [][]byte
	publishErr error
	appendErr  error
}

func (m *mockRedis) PublishSSE(_ context.Context, _ string, payload []byte) error {
	m.mu.Lock()
	defer m.mu.Unlock()
	if m.publishErr != nil {
		return m.publishErr
	}
	m.published = append(m.published, payload)
	return nil
}

func (m *mockRedis) RingBufferAppend(_ context.Context, _ string, jsonRow []byte, _ int64) error {
	m.mu.Lock()
	defer m.mu.Unlock()
	if m.appendErr != nil {
		return m.appendErr
	}
	m.appended = append(m.appended, jsonRow)
	return nil
}

// decodeBody разбирает JSON-тело ответа.
func decodeBody(t *testing.T, rec *httptest.ResponseRecorder) map[string]any {
	t.Helper()
	var body map[string]any
	if err := json.NewDecoder(rec.Body).Decode(&body); err != nil {
		t.Fatalf("ошибка декодирования JSON: %v", err)
	}
	return body
}

// setupHandler создаёт Handler с моками и регистрирует в mux.
func setupHandler(db DBWriter, redis RedisPublisher) *http.ServeMux {
	mux := http.NewServeMux()
	h := NewHandler(db, redis, "test-pump")
	h.Register(mux)
	return mux
}

// postJSON отправляет POST запрос с JSON-телом.
func postJSON(mux http.Handler, body any) *httptest.ResponseRecorder {
	b, _ := json.Marshal(body)
	req := httptest.NewRequest(http.MethodPost, "/api/sensors", bytes.NewReader(b))
	req.Header.Set("Content-Type", "application/json")
	rec := httptest.NewRecorder()
	mux.ServeHTTP(rec, req)
	return rec
}

// ── Тесты обработчика ─────────────────────────────────────────────────────────

func TestHandler_Success(t *testing.T) {
	db := &mockDB{}
	rds := &mockRedis{}
	mux := setupHandler(db, rds)

	rec := postJSON(mux, validRequest())

	if rec.Code != http.StatusCreated {
		t.Fatalf("статус: получен %d, ожидался %d", rec.Code, http.StatusCreated)
	}

	body := decodeBody(t, rec)
	if body["status"] != "ok" {
		t.Errorf("status: получено %v, ожидалось %q", body["status"], "ok")
	}
	if body["pump_id"] != "test-pump" {
		t.Errorf("pump_id: получено %v", body["pump_id"])
	}

	// Проверка записи в БД.
	inserted, ok := db.lastInserted()
	if !ok {
		t.Fatal("InsertSensorData не вызван")
	}
	if inserted.Vibration != 2.15 {
		t.Errorf("Vibration: получено %v, ожидалось 2.15", inserted.Vibration)
	}

	// Проверка публикации в Redis.
	rds.mu.Lock()
	defer rds.mu.Unlock()
	if len(rds.published) != 1 {
		t.Errorf("PublishSSE вызовов: %d, ожидалось 1", len(rds.published))
	}
	if len(rds.appended) != 1 {
		t.Errorf("RingBufferAppend вызовов: %d, ожидалось 1", len(rds.appended))
	}
}

func TestHandler_НевалидныйJSON(t *testing.T) {
	mux := setupHandler(&mockDB{}, &mockRedis{})

	req := httptest.NewRequest(http.MethodPost, "/api/sensors", bytes.NewReader([]byte("{bad")))
	req.Header.Set("Content-Type", "application/json")
	rec := httptest.NewRecorder()
	mux.ServeHTTP(rec, req)

	if rec.Code != http.StatusBadRequest {
		t.Fatalf("статус: получен %d, ожидался %d", rec.Code, http.StatusBadRequest)
	}

	body := decodeBody(t, rec)
	if body["error"] != "невалидный JSON" {
		t.Errorf("error: получено %v", body["error"])
	}
}

func TestHandler_ПолеВнеДиапазона(t *testing.T) {
	mux := setupHandler(&mockDB{}, &mockRedis{})

	// vibration=50.0 — выше максимума 15.0.
	rec := postJSON(mux, SensorRequest{
		Vibration: 50.0, Temperature: 50, Pressure: 10,
		SuctionPressure: 2, Current: 50,
	})

	if rec.Code != http.StatusBadRequest {
		t.Fatalf("статус: получен %d, ожидался %d", rec.Code, http.StatusBadRequest)
	}

	body := decodeBody(t, rec)
	if body["error"] != "ошибка валидации" {
		t.Errorf("error: получено %v", body["error"])
	}
}

func TestHandler_МетодНеРазрешен(t *testing.T) {
	mux := setupHandler(&mockDB{}, &mockRedis{})

	req := httptest.NewRequest(http.MethodGet, "/api/sensors", nil)
	rec := httptest.NewRecorder()
	mux.ServeHTTP(rec, req)

	if rec.Code != http.StatusMethodNotAllowed {
		t.Fatalf("статус: получен %d, ожидался %d", rec.Code, http.StatusMethodNotAllowed)
	}
}

func TestHandler_ОшибкаБД(t *testing.T) {
	db := &mockDB{err: context.DeadlineExceeded}
	mux := setupHandler(db, &mockRedis{})

	rec := postJSON(mux, validRequest())

	if rec.Code != http.StatusInternalServerError {
		t.Fatalf("статус: получен %d, ожидался %d", rec.Code, http.StatusInternalServerError)
	}

	body := decodeBody(t, rec)
	if body["error"] != "ошибка записи в БД" {
		t.Errorf("error: получено %v", body["error"])
	}
}

func TestHandler_RedisNil(t *testing.T) {
	db := &mockDB{}
	mux := setupHandler(db, nil) // Redis=nil.

	rec := postJSON(mux, validRequest())

	if rec.Code != http.StatusCreated {
		t.Fatalf("статус: получен %d, ожидался %d", rec.Code, http.StatusCreated)
	}

	// Запись в БД должна была произойти.
	if _, ok := db.lastInserted(); !ok {
		t.Error("InsertSensorData не вызван при Redis=nil")
	}
}

func TestHandler_ОшибкаРедис(t *testing.T) {
	db := &mockDB{}
	rds := &mockRedis{publishErr: context.DeadlineExceeded}
	mux := setupHandler(db, rds)

	rec := postJSON(mux, validRequest())

	// Ошибка Redis не должна блокировать ответ — всё равно 201.
	if rec.Code != http.StatusCreated {
		t.Fatalf("статус: получен %d, ожидался %d (Redis-ошибка не должна блокировать)", rec.Code, http.StatusCreated)
	}

	// Запись в БД должна была произойти.
	if _, ok := db.lastInserted(); !ok {
		t.Error("InsertSensorData не вызван при ошибке Redis")
	}
}
