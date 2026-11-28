import os

# The host counts threads against a small per-account process limit. numpy's
# BLAS libraries otherwise start one thread per CPU core (64 here) in every
# process that loads them, so keep them single threaded. Set before anything
# can import numpy; an explicit value in the environment still wins.
for _var in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_var, "1")

import pymysql  # noqa: E402

pymysql.install_as_MySQLdb()
