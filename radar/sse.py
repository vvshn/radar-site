"""
radar/sse.py — Server-Sent Events: подписка клиентов и рассылка.

Экспорт:
  * stream()        — view-функция GET /stream. Определена на module-level
                      (не closure внутри register): tests/test_web.py::
                      TestSSE::test_stream_source_has_per_iteration_timeout_check
                      делает inspect.getsource(stream) и проверяет текст.
  * _broadcast(data) — вызывается из data-loop для рассылки событий всем
                      подписчикам. Должен быть импортируем снаружи
                      (web_dashboard._data_loop → здесь).
  * register(app)   — регистрация роута через add_url_rule (обычный @app.route
                      сработал бы только при импорте модуля app'ом, а нам
                      важна поздняя привязка в init).

Инварианты (ВАЖНО — см. docstring radar.state):

  Single-process: очереди _sse_queues/_sse_ip_map живут в памяти процесса.
  При gunicorn multi-worker рассылка из одного воркера НЕ достигнет клиентов,
  подключённых к другому. Поэтому в gunicorn.conf.py жёстко задан workers=1
  (или sync-модель c shared state через Redis/pub-sub — это вне текущей
  архитектуры РАДАР).

  Memory lifecycle: finally-блок в generate() ОБЯЗАН снять q_sse из
  _sse_queues и из _sse_ip_map[ip] — иначе при разрыве соединения мусорная
  очередь остаётся навсегда, и лимит MAX_SSE_TOTAL исчерпается за сутки
  работы. Генератор закрывается Flask'ом при close() HTTP-ответа → finally
  отрабатывает гарантированно.
"""

import json
import logging
import queue
import time

from flask import Flask, Response, jsonify, session, stream_with_context

from radar import config as cfg

from radar.auth import _get_client_ip, login_required
from radar.state import (
    _sse_ip_map,
    _sse_lock,
    _sse_queues,
    _stop_event,
)

logger = logging.getLogger(__name__)


def _broadcast(data: dict) -> None:
    msg  = f"data: {json.dumps(data, ensure_ascii=False)}\n\n"
    overflow_event = (
        f"event: overflow\n"
        f"data: {json.dumps({'reason': 'slow_client'})}\n\n"
    )
    dead = []
    with _sse_lock:
        queues = list(_sse_queues)
    for qq in queues:
        try:
            qq.put_nowait(msg)
        except queue.Full:
            # Очередь клиента переполнена → клиент медленнее, чем поток данных.
            # Drainаем половину буфера и помещаем явное событие overflow,
            # чтобы фронтенд мог честно показать "соединение перегружено"
            # вместо молчаливой потери данных.
            drained = 0
            try:
                while drained < qq.maxsize // 2:
                    qq.get_nowait()
                    drained += 1
            except queue.Empty:
                pass
            try:
                qq.put_nowait(overflow_event)
                qq.put_nowait(msg)
            except queue.Full:
                dead.append(qq)
            logger.warning("[sse] клиентская очередь переполнена, drained=%d", drained)
    if dead:
        with _sse_lock:
            for qq in dead:
                try:
                    _sse_queues.remove(qq)
                except ValueError:
                    pass
            logger.warning("[sse] удалено %d мёртвых очередей", len(dead))


@login_required
def stream():
    ip = _get_client_ip()
    q_sse: queue.Queue = queue.Queue(maxsize=50)

    with _sse_lock:
        # Лимит общего числа SSE-соединений
        if len(_sse_queues) >= cfg.MAX_SSE_TOTAL:
            logger.warning("[sse] отклонено: достигнут глобальный лимит (%d)", cfg.MAX_SSE_TOTAL)
            return jsonify({"error": "Слишком много подключений"}), 429

        # Лимит SSE-соединений с одного IP
        ip_queues = _sse_ip_map[ip]
        # Очистка мёртвых ссылок — очереди, уже удалённые из _sse_queues
        ip_queues[:] = [qq for qq in ip_queues if qq in _sse_queues]
        if len(ip_queues) >= cfg.MAX_SSE_PER_IP:
            logger.warning("[sse] отклонено: IP %s превысил лимит (%d)", ip, cfg.MAX_SSE_PER_IP)
            return jsonify({"error": "Слишком много подключений с одного IP"}), 429

        _sse_queues.append(q_sse)
        ip_queues.append(q_sse)

    session_time = session.get("last_active", time.time())

    def generate():
        try:
            yield f"data: {json.dumps({'type': 'connected'})}\n\n"
            while not _stop_event.is_set():
                # Проверка session timeout на КАЖДОЙ итерации (и на сообщении,
                # и на heartbeat). Раньше проверялось каждые 60 сообщений —
                # пользователь с истекшей сессией мог продолжать получать
                # до ~60 следующих событий. Теперь соединение рвётся сразу.
                if time.time() - session_time > cfg.SESSION_TIMEOUT:
                    yield f"data: {json.dumps({'type': 'session_expired'})}\n\n"
                    break
                try:
                    msg = q_sse.get(timeout=15)
                    yield msg
                except queue.Empty:
                    yield ": heartbeat\n\n"
        finally:
            with _sse_lock:
                try:
                    _sse_queues.remove(q_sse)
                except ValueError:
                    pass
                ip_list = _sse_ip_map.get(ip)
                if ip_list is not None:
                    try:
                        ip_list.remove(q_sse)
                    except ValueError:
                        pass
                    if not ip_list:
                        _sse_ip_map.pop(ip, None)

    return Response(stream_with_context(generate()), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


def register(app: Flask) -> None:
    """Регистрирует /stream. Используем add_url_rule (а не @app.route в
    теле функции), чтобы stream остался обычной module-level функцией —
    так её может импортировать тест через `from web_dashboard import stream`
    и проверить inspect.getsource."""
    app.add_url_rule("/stream", endpoint="stream", view_func=stream)
