"""Loaded by the package itself, before yfinance. On a Mac behind a company proxy, yfinance's bundled
CAs reject the proxy's certificate, so also use the CAs the system already trusts. Verification stays on."""

import os
import subprocess
import sys
from pathlib import Path

CA = Path("cache/ca.pem")

if sys.platform == "darwin" and not os.environ.get("CURL_CA_BUNDLE"):
    import ssl

    import certifi

    system = subprocess.run(["security", "find-certificate", "-a", "-p", "/Library/Keychains/System.keychain"],
                            capture_output=True, text=True, check=True).stdout
    CA.parent.mkdir(exist_ok=True)
    CA.write_text(Path(certifi.where()).read_text() + system)
    ssl.create_default_context(cafile=str(CA))  # fail here, clearly, if the bundle is unusable
    for var in ("CURL_CA_BUNDLE", "SSL_CERT_FILE", "REQUESTS_CA_BUNDLE"):
        os.environ[var] = str(CA.resolve())
