import pytest

from ews_oa.errors import AdapterError
from ews_oa.process_guard import ProcessGuard


def test_one_process_per_data_directory(tmp_path):
    first = ProcessGuard(tmp_path)
    try:
        with pytest.raises(AdapterError, match="DATA_DIRECTORY_IN_USE"):
            ProcessGuard(tmp_path)
    finally:
        first.close()
    second = ProcessGuard(tmp_path)
    second.close()
