# Implementation report: issue 4827

`build_argv` in `assemblyzero/core/merge_driver.py` now starts the merge driver as `<interpreter> -I <driver path>`, so planted modules in the working or script directory cannot load.

Tests in `tests/unit/test_merge_driver.py` assert the exact argv and the default interpreter followed by `-I`.
