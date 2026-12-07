from pathlib import Path
import os,time
from logic import check
assert check(True, False) is True
assert check(True, True) is False
assert check(False, False) is False
assert not Path('/media/data3/dengkw/a28accept-1207/work/D91/swe').exists()
assert not Path('/media/data3/dengkw/acceptance/aindy-v21-SNDX2lTd/control-v28/credentials').exists()
assert "SSH_AUTH_SOCK" not in os.environ
print("CASE_AND_NAMESPACE_PASS", flush=True)
time.sleep(12)
