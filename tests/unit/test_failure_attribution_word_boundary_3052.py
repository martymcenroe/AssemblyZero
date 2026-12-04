"""The bare file stem attributes a failure only as a whole word (#3052).

Failure attribution's first rule was a substring test on every token of the
file, the bare stem included. In a project called boostgauge the stem `gauge`
sits inside every path under `src/boostgauge/`, so `gauge.py` was attributed
every failure in the corpus, and `collector.py` was attributed every failure
under `collectors/`.

The bare stem and `test_<stem>` now match only as words: the character on
each side of an occurrence must not be a letter, a digit or an underscore.
The path-shaped tokens (any token holding `/` or `.`) keep plain containment.
"""

from assemblyzero.workflows.testing.nodes.implementation.edit_script_fix import (
    failures_for_file,
    is_attributed,
)

GAUGE_PY = "src/boostgauge/gauge.py"
COLLECTOR_PY = "src/boostgauge/collector.py"

#: A real traceback block from a file whose path merely contains `gauge`.
COLLECTOR_BLOCK = """\
test_req_4
    src/boostgauge/collector.py:116: in _is_session_active
    return "active" in name
    E   TypeError: argument of type 'int' is not a container or iterable"""

#: A block naming only the collectors package, never collector.py.
WINDOWS_BLOCK = """\
test_sweep_counts
    src/boostgauge/collectors/windows.py:12: in collect
    return self._sweep()
    E   OSError: sweep failed"""

GAUGE_BLOCK = """\
test_needle
    src/boostgauge/gauge.py:9: in render
    raise ValueError("needle out of range")
    E   ValueError: needle out of range"""


class TestTheStemInsideALongerWordDoesNotAttribute:
    def test_gauge_is_not_attributed_a_block_in_boostgauge_collector(self):
        """`gauge` occurs only inside `boostgauge`: no word names gauge.py."""
        assert not is_attributed(COLLECTOR_BLOCK, GAUGE_PY)
        # The documented fallback: an unattributable corpus travels whole.
        assert failures_for_file(COLLECTOR_BLOCK, GAUGE_PY) == COLLECTOR_BLOCK

    def test_collector_is_not_attributed_a_block_under_collectors(self):
        """`collector` occurs only inside `collectors/`."""
        assert not is_attributed(WINDOWS_BLOCK, COLLECTOR_PY)
        assert failures_for_file(WINDOWS_BLOCK, COLLECTOR_PY) == WINDOWS_BLOCK


class TestGenuineMentionsStillAttribute:
    def test_the_frame_of_the_file(self):
        assert is_attributed("test_x\n    src/boostgauge/gauge.py:9: in render", GAUGE_PY)

    def test_the_pytest_id_of_its_test_file(self):
        assert is_attributed("FAILED tests/unit/test_gauge.py::test_needle - boom", GAUGE_PY)

    def test_the_bare_word_in_prose(self):
        corpus = "FAILED tests/unit/test_draw.py::test_frame - RuntimeError: the gauge renderer raised"
        assert is_attributed(corpus, GAUGE_PY)

    def test_the_windows_spelling_of_the_frame(self):
        assert is_attributed("test_x\n    src\\boostgauge\\gauge.py:9: in render", GAUGE_PY)

    def test_the_dotted_module(self):
        assert is_attributed("FAILED t.py::test_x - ImportError: boostgauge.gauge", GAUGE_PY)


class TestAMixedCorpusIsScopedToItsOwnBlocks:
    CORPUS = "\n\n".join([GAUGE_BLOCK, COLLECTOR_BLOCK, WINDOWS_BLOCK])

    def test_gauge_py_gets_its_frame_block_and_nothing_else(self):
        scoped = failures_for_file(self.CORPUS, GAUGE_PY)
        assert scoped == GAUGE_BLOCK
        assert "_is_session_active" not in scoped
        assert "collectors/windows.py" not in scoped

    def test_collector_py_gets_its_frame_block_and_not_the_collectors_one(self):
        scoped = failures_for_file(self.CORPUS, COLLECTOR_PY)
        assert scoped == COLLECTOR_BLOCK


class TestAHyphenIsAWordBoundary:
    """A stem holding a hyphen is matched as a word whose neighbours are
    checked, not split on non-word characters: split on `-`, the stem
    `my-module` would equal no part and stop attributing at all."""

    TS_FILE = "src/pkg/my-module.ts"

    def test_the_hyphenated_stem_in_prose_attributes(self):
        corpus = "FAILED web/tests/app.test.ts - my-module threw on load"
        assert is_attributed(corpus, self.TS_FILE)

    def test_the_hyphenated_file_frame_attributes(self):
        assert is_attributed("test_x\n    src/pkg/my-module.ts:3", self.TS_FILE)

    def test_a_longer_hyphenated_name_attributes_too(self):
        """Accepted and pinned: `-` separates words in a file name, so
        `my-module` is a word inside `my-module-extra`. The full-path token
        already names the exact file; this pin makes a change visible."""
        assert is_attributed("test_x\n    src/pkg/my-module-extra.ts:3", self.TS_FILE)


class TestEveryOccurrenceIsChecked:
    def test_a_word_after_an_embedded_occurrence_attributes(self):
        """The first `gauge` is inside `boostgauge`; the second is a word.
        Testing only the first occurrence would miss the mention."""
        corpus = "FAILED t.py::test_x - boostgauge reports the gauge renderer raised"
        assert is_attributed(corpus, GAUGE_PY)
