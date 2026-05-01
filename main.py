"""
main.py — точка входа системы РАДАР.

Запуск:
    python main.py --web              # HTTPS на порту 5000
    python main.py --web --http       # HTTP (только разработка)
    python main.py --web --port 8080  # другой порт
    python main.py                    # консольный режим
"""

import argparse
import logging
import os
import signal
import time

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger(__name__)

_running = True


def _handle_signal(sig, frame):
    global _running
    logger.info("Сигнал %s — завершение...", signal.Signals(sig).name)
    _running = False


signal.signal(signal.SIGINT, _handle_signal)
signal.signal(signal.SIGTERM, _handle_signal)


def _ensure_users() -> None:
    from radar.cli.init_users import create_default_users
    create_default_users()


def _ensure_ssl() -> tuple:
    from radar.config import CERT_FILE, KEY_FILE
    if not os.path.exists(CERT_FILE) or not os.path.exists(KEY_FILE):
        logger.info("SSL-сертификат не найден — генерирую...")
        from radar.cli.generate_cert import generate
        generate()
    return CERT_FILE, KEY_FILE


def run_console(args: argparse.Namespace) -> None:
    from radar.core.anomaly_detector import AlertLevel, AnomalyDetector
    from radar.core.data_simulator import PumpSimulator
    from radar.core.monitoring_system import MonitoringRecord, MonitoringSystem

    simulator = PumpSimulator(failure_mode=args.mode, degradation_rate=args.rate)
    detector  = AnomalyDetector(window_size=30)
    system    = MonitoringSystem(detector, alert_cooldown=30.0)

    def console_alert(record: MonitoringRecord) -> None:
        r, d = record.report, record.data
        logger.warning(
            "🚨 [%s] health=%.1f | V=%.3f T=%.1f P=%.3f Ps=%.2f I=%.2f",
            r.alert_level.value, r.health,
            d.get("vibration", 0), d.get("temperature", 0),
            d.get("pressure", 0), d.get("suction_pressure", 0),
            d.get("current", 0),
        )

    system.add_alert_callback(console_alert)

    from radar.integrations.telegram_bot import TelegramBot, make_alert_callback
    bot = TelegramBot.from_env()
    if bot:
        if bot.allowed_chat_id:
            system.add_alert_callback(
                make_alert_callback(bot),
                levels=[AlertLevel.CRITICAL, AlertLevel.FAILURE],
            )
        bot.start()

    logger.info("Запуск | режим=%s | деградация=%.5f", args.mode, args.rate)
    step = 0
    while _running:
        data   = simulator.generate()
        system.process(data)
        step  += 1

        if step % 10 == 0:
            avg = sum(system.recent_health(20)) / max(len(system.recent_health(20)), 1)
            logger.info("Шаг %d | деградация=%.4f | avg health=%.1f",
                        step, simulator.degradation_level, avg)

        if simulator.degradation_level >= 1.0:
            logger.critical("💥 Полный отказ на шаге %d!", step)
            break

        time.sleep(args.interval)

    logger.info("Завершено. Шагов: %d", step)


def run_web(args: argparse.Namespace) -> None:
    # FIX #7: init_app вместо двойной инициализации
    from radar.app import app, init_app, shutdown
    init_app(
        failure_mode=args.mode,
        degradation_rate=args.rate,
        http_mode=args.http,
    )

    ssl_context = None
    if not args.http:
        cert, key   = _ensure_ssl()
        ssl_context = (cert, key)
        protocol    = "https"
    else:
        protocol = "http"
        logger.warning("⚠️  Запуск без HTTPS — только для разработки!")

    host = args.host
    # Строковое сравнение для warning'а оператору, не реальный bind.
    if host == "0.0.0.0":  # nosec B104
        logger.warning("⚠️  Привязка к 0.0.0.0 — сервер доступен извне!")

    logger.info("=" * 55)
    logger.info("  РАДАР — Система мониторинга ЦН-1000-180-3")
    logger.info("  Адрес: %s://%s:%d", protocol, host, args.port)
    # FIX #1: пароль НЕ выводится в лог
    logger.info("  Логин по умолчанию: admin")
    if not args.http:
        logger.info("  Браузер покажет предупреждение SSL —")
        logger.info("  нажмите 'Подробнее' → 'Перейти на сайт'")
    logger.info("=" * 55)

    try:
        app.run(
            debug=False,
            host=host,
            port=args.port,
            ssl_context=ssl_context,
            use_reloader=False,
        )
    finally:
        # FIX #19: корректная остановка при завершении
        shutdown()


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="РАДАР — Система мониторинга")
    p.add_argument("--web",      action="store_true",       help="Веб-дашборд")
    p.add_argument("--http",     action="store_true",       help="HTTP (только разработка)")
    p.add_argument("--mode",     default="bearing",
                   choices=["bearing", "seal", "overload"], help="Сценарий отказа")
    p.add_argument("--rate",     type=float, default=0.0004, help="Скорость деградации")
    p.add_argument("--interval", type=float, default=1.0,    help="Интервал (с) [консоль]")
    p.add_argument("--host",     default="127.0.0.1",        help="Адрес привязки (по умолчанию 127.0.0.1)")
    p.add_argument("--port",     type=int,   default=5000,   help="Порт")
    return p.parse_args()


if __name__ == "__main__":
    _ensure_users()
    args = parse_args()
    if args.web:
        run_web(args)
    else:
        run_console(args)
