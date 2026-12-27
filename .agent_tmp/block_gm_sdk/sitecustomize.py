# Prove gm_main_sector_rotation tests work with NO real gm SDK importable.
import sys

class _BlockGm:
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "gm" or fullname.startswith("gm."):
            raise ModuleNotFoundError("No module named 'gm' (blocked by test harness)")
        return None

sys.meta_path.insert(0, _BlockGm())
