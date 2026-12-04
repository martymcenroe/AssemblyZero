"""Tests that run from a subfolder of tests/unit/ on purpose (#3281).

The live-model-call guard used to reach only files directly in tests/unit/.
A test here proves it reaches the subfolders too, from inside one.
"""
