"""
radar/sse.py — Server-Sent Events: подписка клиентов и рассылка.

Экспорт:
  * stream()           — view-функция GET /stream. Определена на module-level
                         (не closure внутри register): tests/test_web.py::
                         TestSSE::test_stream_source_has_per_iteration_timeout_check
                         делает inspect.getsource(stream) и проверяет текст.
  * _broadcast(data)   — вызывается из data-loop для рассылки событий всем
                         подписчикам. Должен быть импортируем снаружи
                         (web_dashboard._data_loop → здесь).
  * _distribute_data   — рассылка по локальным SSE-очередям. Используется
                         как из _broadcast, так и из Redis SSE subscriber.
  * register(app)      — регистрация роута через add_url_rule.

Инварианты:

  SSE с Redis Pub/Sub:
    _broadcast() рассылает данные по локальным очередям И публикует в Redis.
    Фоновый subscriber-поток (radar.redis_client) получает сообщения от других
    pod'ов и вызывает _distribute_data. Поле _source (PROCESS_ID) позволяет
    подписчику пропустить собственные сообщения и избежать двойной доставки.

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

from radar import redis_client

logger = logging.getLogger(__name__)


# ── Рассылка по локальным очередям ──────────────────────────────────────────
# _distribute_data — вынесена из _broadcast для повторного использования:
# вызывается как из _broadcast (источник — data_loop), так и из subscriber'а
# Redis (источник — другой pod). В обоих случаях логика overflow одна и та же.

def _distribute_data(data: dict) -> None:
    """Рассылает data dict по локальным SSE-очередям как SSE-событие.

    Обрабатывает переполнение клиентских очередей: drainит половину буфера
    и отправляет событие overflow, чтобы фронтенд показал «перегрузка».
    Мёртвые (заблокированные) очереди удаляются.
    """
    msg = f"data: {json.dumps(data, ensure_ascii=False)}\n\n"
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


def _broadcast(data: dict) -> None:
    """Рассылка данных SSE-клиентам: локально + через Redis для других подов.

    1. _distribute_data — доставка в локальные queue.Queue (быстро, без сети).
    2. redis_client.sse_publish — публикация в Redis Pub/Sub для cross-pod
       доставки. Subscriber-поток в других процессах получит сообщение и
       вызовет _distribute_data у себя.
    """
    _distribute_data(data)
    # Публикуем в Redis для межпроцессной доставки (fire-and-forget).
    # При недоступности Redis — локальная доставка уже выполнена.
    redis_client.sse_publish(cfg.PUMP_ID, data)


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


def register(app: Flask, limiter=None) -> None:
    """Регистрирует /stream. Используем add_url_rule (а не @app.route в
    теле функции), чтобы stream остался обычной module-level функцией —
    так её может импортировать тест через `from web_dashboard import stream`
    и проверить inspect.getsource."""
    app.add_url_rule("/stream", endpoint="stream", view_func=stream)
    if limiter is not None:
        limiter.exempt(stream)
