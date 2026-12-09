from .base import *

LINUXLAB_PROFILE = "test"
LINUXLAB_CAN_AUTHOR = False
LINUXLAB_CAN_IMPORT_PACKAGES = False
LINUXLAB_CAN_SERVE_LEARNER_CONTENT = False

DATABASES = {"default": database_config("linuxlab_test")}

# ADR-016: no test may ask GitHub anything. A test that confirms a bug
# supplies its own verifier fixture; one that forgets fails loudly here.
LINUXLAB_GITHUB_ISSUE_VERIFIER = "linuxlab.ops.github.refuse_network_in_tests"
