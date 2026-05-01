"""
generate_cert.py — генерация самоподписанного SSL-сертификата.

Запуск: python generate_cert.py
Создаёт: cert.pem, key.pem
"""

import os
import datetime
import ipaddress
import sys

# FIX #3: убран автоматический pip install — если нет cryptography, выдаём ошибку
try:
    from cryptography import x509
    from cryptography.x509.oid import NameOID
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
except ImportError:
    print("ОШИБКА: Библиотека 'cryptography' не установлена.")
    print("Выполните: pip install cryptography")
    sys.exit(1)

from radar.config import CERT_FILE, KEY_FILE


def generate() -> None:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    subject = issuer = x509.Name([
        x509.NameAttribute(NameOID.COUNTRY_NAME,        "RU"),
        x509.NameAttribute(NameOID.ORGANIZATION_NAME,   "RADAR Monitoring System"),
        x509.NameAttribute(NameOID.COMMON_NAME,         "localhost"),
    ])

    # FIX #13: заменён utcnow() на now(UTC)
    now = datetime.datetime.now(datetime.timezone.utc)

    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(now + datetime.timedelta(days=3650))
        .add_extension(
            x509.SubjectAlternativeName([
                x509.DNSName("localhost"),
                x509.IPAddress(ipaddress.IPv4Address("127.0.0.1")),
            ]),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )

    with open(KEY_FILE, "wb") as f:
        f.write(key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.TraditionalOpenSSL,
            encryption_algorithm=serialization.NoEncryption(),
        ))
    os.chmod(KEY_FILE, 0o600)

    with open(CERT_FILE, "wb") as f:
        f.write(cert.public_bytes(serialization.Encoding.PEM))

    print("✅ SSL-сертификат создан (действителен 10 лет)")
    print(f"   Сертификат: {CERT_FILE}")
    print(f"   Ключ:       {KEY_FILE}")


if __name__ == "__main__":
    if os.path.exists(CERT_FILE) and os.path.exists(KEY_FILE):
        print("Сертификат уже существует. Удалите cert.pem и key.pem для перегенерации.")
    else:
        generate()
