"""A virtual printer's start keeps its certificate while nothing it names has changed.

Every start – the supervisor restarts a VP whose services are down every 10–300 s – deleted the VP's certificate and
wrote a new one into ``virtual_printer/certs/<id>``, so a backup copying that folder meanwhile failed with «Source
directory changed», and the files changed for no reason. The certificate is now written again only when it would
serve something else: another serial (a model change, proxy mode's printer serial), other addresses (the bind or
remote interface IP, the host's own IP), another CA, a key that is not its own, a chain that does not end in the CA,
or an end of validity within ``CA_EXPIRY_THRESHOLD_DAYS``.
"""

from unittest.mock import patch

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from backend.app.services.virtual_printer import certificate
from backend.app.services.virtual_printer.certificate import CertificateService
from backend.app.services.virtual_printer.manager import VirtualPrinterInstance


def _vp(tmp_path, **overrides) -> VirtualPrinterInstance:
    kwargs = {
        "vp_id": 1,
        "name": "BamDude",
        "mode": "file_manager",
        "model": "C11",
        "access_code": "12345678",
        "serial_suffix": "391800001",
        "base_dir": tmp_path,
    }
    kwargs.update(overrides)
    return VirtualPrinterInstance(**kwargs)


def _leaf(vp) -> x509.Certificate:
    return x509.load_pem_x509_certificates(vp.cert_path.read_bytes())[0]


def _written(vp) -> tuple[bytes, bytes, int, int]:
    return (
        vp.cert_path.read_bytes(),
        vp.key_path.read_bytes(),
        vp.cert_path.stat().st_mtime_ns,
        vp.key_path.stat().st_mtime_ns,
    )


def test_a_restart_with_nothing_changed_keeps_the_certificate(tmp_path):
    vp = _vp(tmp_path)
    vp.generate_certificates()
    before = _written(vp)

    vp.generate_certificates()

    assert _written(vp) == before


def test_another_serial_gets_a_new_certificate(tmp_path):
    vp = _vp(tmp_path)
    vp.generate_certificates()
    old_serial = vp.serial

    vp.model = "C12"
    vp.generate_certificates()

    assert vp.serial != old_serial
    assert _leaf(vp).subject.get_attributes_for_oid(NameOID.COMMON_NAME)[0].value == vp.serial


def test_another_bind_address_gets_a_new_certificate(tmp_path):
    vp = _vp(tmp_path)
    vp.generate_certificates()
    before = _written(vp)

    vp.bind_ip = "10.9.8.7"
    vp.generate_certificates()

    assert _written(vp) != before
    ips = {
        str(ip)
        for ip in _leaf(vp)
        .extensions.get_extension_for_class(x509.SubjectAlternativeName)
        .value.get_values_for_type(x509.IPAddress)
    }
    assert "10.9.8.7" in ips


def test_another_host_address_gets_a_new_certificate(tmp_path):
    vp = _vp(tmp_path)
    with patch.object(certificate, "_get_local_ip", return_value="192.168.50.10"):
        vp.generate_certificates()
    before = _written(vp)

    with patch.object(certificate, "_get_local_ip", return_value="192.168.50.11"):
        vp.generate_certificates()

    assert _written(vp) != before


def test_a_key_that_is_not_the_certificates_gets_a_new_certificate(tmp_path):
    vp = _vp(tmp_path)
    vp.generate_certificates()
    stranger = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    vp.key_path.write_bytes(
        stranger.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL, serialization.NoEncryption()
        )
    )

    vp.generate_certificates()

    key = serialization.load_pem_private_key(vp.key_path.read_bytes(), password=None)
    assert key.public_key().public_numbers() == _leaf(vp).public_key().public_numbers()


def test_a_rotated_ca_gets_a_new_certificate(tmp_path):
    vp = _vp(tmp_path)
    vp.generate_certificates()
    before = _written(vp)
    other = CertificateService(cert_dir=tmp_path / "other", serial="01P00A391800002")
    other.ensure_certificates()
    vp._cert_service.ca_cert_path.write_bytes(other.ca_cert_path.read_bytes())
    vp._cert_service.ca_key_path.write_bytes(other.ca_key_path.read_bytes())

    vp.generate_certificates()

    assert _written(vp) != before
    chain = x509.load_pem_x509_certificates(vp.cert_path.read_bytes())
    assert chain[1] == x509.load_pem_x509_certificate(other.ca_cert_path.read_bytes())


def test_a_certificate_near_its_end_gets_a_new_one(tmp_path):
    vp = _vp(tmp_path)
    vp.generate_certificates()
    before = _written(vp)
    leaf_days = (_leaf(vp).not_valid_after_utc - _leaf(vp).not_valid_before_utc).days

    # A threshold past the leaf's whole life (and the CA's too) makes it «about to expire».
    with patch.object(certificate, "CA_EXPIRY_THRESHOLD_DAYS", leaf_days + 1):
        vp.generate_certificates()

    assert _written(vp) != before


def test_an_unreadable_certificate_gets_a_new_one(tmp_path):
    vp = _vp(tmp_path)
    vp.generate_certificates()
    vp.cert_path.write_bytes(b"not a certificate")

    vp.generate_certificates()

    assert _leaf(vp).subject.get_attributes_for_oid(NameOID.COMMON_NAME)[0].value == vp.serial


def test_a_certificate_not_valid_yet_gets_a_new_one(tmp_path):
    """Written while the host clock ran ahead, it was repaired by the next start before; it still is (review r2)."""
    from datetime import UTC, datetime, timedelta

    real = certificate.datetime

    class Ahead(real):
        @classmethod
        def now(cls, tz=None):
            return real.now(tz) + timedelta(days=30)

    vp = _vp(tmp_path)
    vp.generate_certificates()  # the CA, made with the clock right
    with patch.object(certificate, "datetime", Ahead):
        vp._cert_service.delete_printer_certificate()
        vp._cert_service.generate_certificates()
    assert _leaf(vp).not_valid_before_utc > datetime.now(UTC)

    vp.generate_certificates()

    assert _leaf(vp).not_valid_before_utc <= datetime.now(UTC)


def test_a_certificate_built_by_another_recipe_gets_a_new_one(tmp_path):
    """A change to how the certificate is built reaches an install at its next start, not only when a serial,
    an address or the CA changes (review r2)."""
    vp = _vp(tmp_path)
    vp.generate_certificates()
    before = _written(vp)
    recipe = CertificateService._leaf_extensions

    def server_only(self, public_key, ca_cert, san_entries):
        return [
            (x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]), False)
            if isinstance(value, x509.ExtendedKeyUsage)
            else (value, critical)
            for value, critical in recipe(self, public_key, ca_cert, san_entries)
        ]

    with patch.object(CertificateService, "_leaf_extensions", server_only):
        vp.generate_certificates()
        assert _written(vp) != before
        again = _written(vp)
        vp.generate_certificates()
        assert _written(vp) == again
    usage = _leaf(vp).extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
    assert list(usage) == [x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]


def test_a_ca_not_valid_yet_does_not_make_every_start_rewrite_the_certificate(tmp_path):
    """A CA made while the clock ran ahead is not rotated (every slicer would import it again), and a new certificate
    never starts before its CA: such a certificate is the best one there is and is kept (review r3, F1)."""
    from datetime import timedelta

    real = certificate.datetime

    class Ahead(real):
        @classmethod
        def now(cls, tz=None):
            return real.now(tz) + timedelta(days=30)

    vp = _vp(tmp_path)
    with patch.object(certificate, "datetime", Ahead):
        vp.generate_certificates()  # the CA and the certificate, both starting in the future
    vp.generate_certificates()  # the clock is right again
    before = _written(vp)

    vp.generate_certificates()
    vp.generate_certificates()

    assert _written(vp) == before
