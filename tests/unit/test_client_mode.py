"""Thin mode by default, Thick mode only for a server that demands NNE."""

import oracledb
import pytest
from oracledb import errors

from db_context import client_mode
from db_context.client_mode import (
    THICK_MODE_MARKER,
    choose_thick_mode,
    nne_refusal,
)


def _error(error_num, cause=None, **args):
    """The exception python-oracledb raises for ``error_num``, chained alike."""
    try:
        errors._raise_err(error_num, cause=cause, **args)
    except oracledb.Error as e:
        return e


def _nne_refused():
    # What Thin mode raised against Oracle Free with SQLNET.ENCRYPTION_SERVER
    # = REQUIRED: DPY-6005 for the failed connect, DPY-3001 as its cause.
    nne = _error(
        errors.ERR_FEATURE_NOT_SUPPORTED,
        feature="Native Network Encryption and Data Integrity",
        driver_type="thick",
    )
    return _error(errors.ERR_CONNECTION_FAILED, cause=nne, connection_id="x")


def _wrong_password():
    return oracledb.DatabaseError(
        errors._Error("ORA-01017: invalid credential or not authorized; logon denied")
    )


class _Driver:
    """Stands in for oracledb.connect and init_oracle_client."""

    def __init__(self, monkeypatch, connect_error=None):
        self.logins = 0
        self.thick_lib_dirs = []
        self.connect_error = connect_error
        monkeypatch.setattr(client_mode.oracledb, "connect", self.connect)
        monkeypatch.setattr(
            client_mode.oracledb, "init_oracle_client", self.init_oracle_client
        )

    def connect(self, dsn):
        self.logins += 1
        if self.connect_error is not None:
            raise self.connect_error
        return _Closable()

    def init_oracle_client(self, lib_dir=None):
        self.thick_lib_dirs.append(lib_dir)


class _Closable:
    def close(self):
        pass


def test_dpy_3001_behind_the_failed_connect_needs_thick_mode():
    refusal = nne_refusal(_nne_refused())
    assert refusal.args[0].full_code == "DPY-3001"


def test_listener_refusing_like_ora_12660_needs_thick_mode():
    error = _error(errors.ERR_LISTENER_REFUSED_CONNECTION, error_code="12660")
    assert nne_refusal(error) is error


@pytest.mark.parametrize(
    "error",
    [
        _wrong_password(),
        _error(errors.ERR_CONNECTION_CLOSED),
        _error(errors.ERR_LISTENER_REFUSED_CONNECTION, error_code="12514"),
    ],
    ids=["wrong password", "DPY-4011", "unknown service"],
)
def test_other_failures_stay_thin(error):
    assert nne_refusal(error) is None


def test_server_without_nne_stays_thin(monkeypatch, tmp_path):
    driver = _Driver(monkeypatch)

    assert choose_thick_mode("u/p@db:1521/svc", tmp_path) is False
    assert driver.thick_lib_dirs == []
    assert not (tmp_path / THICK_MODE_MARKER).exists()


def test_server_demanding_nne_switches_to_thick_and_remembers(
    monkeypatch, tmp_path, capsys
):
    driver = _Driver(monkeypatch, connect_error=_nne_refused())

    dsn = "u/secret@db.example:1521/svc"
    assert choose_thick_mode(dsn, tmp_path, "/opt/ic") is True
    assert driver.thick_lib_dirs == ["/opt/ic"]
    assert (tmp_path / THICK_MODE_MARKER).exists()
    # Why, once, in the driver's words, and nothing of the connection string.
    log = capsys.readouterr().err
    assert log.count("switching to Thick mode") == 1
    assert "(DPY-3001: Native Network Encryption" in log
    assert "secret" not in log and "db.example" not in log


def test_remembered_thick_server_skips_the_thin_login(monkeypatch, tmp_path):
    (tmp_path / THICK_MODE_MARKER).touch()
    driver = _Driver(monkeypatch, connect_error=_nne_refused())

    assert choose_thick_mode("u/p@db:1521/svc", tmp_path) is True
    assert driver.logins == 0
    assert driver.thick_lib_dirs == [None]


def test_other_login_failure_raises_and_is_not_remembered(monkeypatch, tmp_path):
    error = _wrong_password()
    driver = _Driver(monkeypatch, connect_error=error)

    with pytest.raises(oracledb.DatabaseError) as raised:
        choose_thick_mode("u/p@db:1521/svc", tmp_path)

    assert raised.value is error
    assert driver.thick_lib_dirs == []
    assert not (tmp_path / THICK_MODE_MARKER).exists()
