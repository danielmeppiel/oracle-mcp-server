"""Thin mode for every server that allows it, Thick mode for those that demand NNE.

python-oracledb's Thin mode speaks Oracle's protocol in Python and needs no
Oracle Client, but it cannot do Native Network Encryption (NNE) or
checksumming. A server whose sqlnet.ora sets SQLNET.ENCRYPTION_SERVER or
SQLNET.CRYPTO_CHECKSUM_SERVER to REQUIRED refuses it at login. Thick mode goes
through the Oracle Client libraries, which negotiate NNE as the server asks.

The mode is fixed per process by the first connection that succeeds. A
synchronous Thin connection that fails leaves it open (an asyncio one would
not: it fixes Thin mode before it dials), so one probe login decides. It
works, and the process stays in Thin mode as before. The server refuses Thin
mode for NNE, and the process loads the Oracle Client and carries on in Thick
mode within the same start.

The connection's cache directory remembers a server that needs Thick mode, so
the next process for it goes straight there instead of failing a login first.
The switch logs the driver's refusal once, so the pod log tells why a process
runs in Thick mode.
"""

import sys
from pathlib import Path
from typing import Optional

import oracledb

THICK_MODE_MARKER = "thick_mode"


def nne_refusal(error: BaseException) -> Optional[BaseException]:
    """The error in ``error``'s chain saying the server insists on NNE, or None.

    NNE here includes checksumming. python-oracledb reports it as DPY-3001,
    the cause of the DPY-6005 of the failed connect. A listener that refuses
    the negotiation answers ORA-12660 instead (DPY-6000 "Similar to
    ORA-12660"). DPY-4011, which python-oracledb 2 gave for it, is left out:
    it also stands for a server that drops connections under load, which
    Thick mode would not cure.
    """
    current: Optional[BaseException] = error
    while current is not None:
        detail = current.args[0] if current.args else None
        code = getattr(detail, "full_code", None)
        if code == "DPY-3001" or "ORA-12660" in str(current):
            return current
        current = current.__cause__
    return None


def choose_thick_mode(
    connection_string: str, cache_dir: Path, lib_dir: Optional[str] = None
) -> bool:
    """Settle this process on Thin or Thick mode and return whether it is Thick.

    Logs in once in Thin mode unless the cache directory already knows the
    server needs Thick mode. A login that fails for any other reason (wrong
    password, unreachable host) raises that error, as the first query would.
    ``lib_dir`` locates the Oracle Client where the system library path does
    not (macOS, a local install); the image puts it on that path.
    """
    marker = cache_dir / THICK_MODE_MARKER
    if not marker.exists():
        try:
            oracledb.connect(connection_string).close()
            return False
        except oracledb.Error as e:
            refusal = nne_refusal(e)
            if refusal is None:
                raise
            # The driver's words only: code and reason, never the address or
            # the login, which the connection string carries.
            reason = str(refusal).splitlines()[0]
            print(
                f"Thin mode refused ({reason}), switching to Thick mode",
                file=sys.stderr,
            )
        marker.touch()
    oracledb.init_oracle_client(lib_dir=lib_dir)
    return True
