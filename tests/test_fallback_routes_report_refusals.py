"""A share that failed everywhere is named for what its routes met.

A refused upload used to read as "All download methods failed", coded no_route,
which sent the rescue looking for a route when Calibre had turned the file away.
"""

import pytest

import backend.main as bs_main

MD5 = "b952ccc999dba94693da7100fe705923"


@pytest.mark.parametrize("met, code", [
    ({}, "no_route"),
    ({"upload_refused": "Calibre-Web did not accept Moby-Dick.pdf."}, "refused"),
    ({"calibre_down": "Calibre-Web is unreachable (login failed)"}, "calibre_down"),
])
def test_a_fetch_that_failed_everywhere_is_named_for_what_it_met(met, code):
    """Every route ends the same way, through _fetch_failed."""
    job = dict(met)

    bs_main._fetch_failed(job, MD5, "Moby-Dick")

    assert job["status"] == "failed"
    assert job["code"] == code
    assert job["stage_detail"] == job["message"]
    if met:
        assert job["message"] == next(iter(met.values()))
    else:
        assert "libgen has no file for md5" in job["message"]
