"""Test-wide setup. server.py and campus_network.py read these at import
time, so they must be set before any test imports server."""
import os
import tempfile

_tmp = tempfile.mkdtemp(prefix="whyphy-tests-")
os.environ["WHYPHY_DB_PATH"] = os.path.join(_tmp, "test.db")      # never the real DB
os.environ["WHYPHY_CAMPUS_NETWORKS"] = "127.0.0.1/32"            # "campus" = localhost
os.environ.pop("WHYPHY_ADMIN_TOKEN", None)
