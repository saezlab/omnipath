"""
Tests of the MiMeDB configuration and of opening its dump.
"""

import gzip

import pytest

from omnipath_core.resource_metadata import Content
from omnipath_resources.inputs_v2 import base, mimedb
from omnipath_resources.internals.cv_terms import LicenseCV, ResourceCv
from omnipath_resources.share import downloads, settings


FILENAME = 'mimedb_2026-11-06.sql.gz'


@pytest.fixture
def no_network(monkeypatch):
    """
    Fails the test if anything is requested from the download manager.
    """

    def download(*args, **kwargs):

        raise AssertionError('Network access')

    monkeypatch.setattr(downloads._PypathDownloadManager, 'download', download)


def test_config():

    config = mimedb.config

    assert config.id is ResourceCv.MIMEDB
    assert config.id.value == 'OM:1730'
    assert config.license is LicenseCV.CC_BY_NC_4_0
    assert Content.MICROBE_METABOLITE in config.content


@pytest.mark.parametrize('force_refresh', [False, True])
def test_local_dump_needs_no_network(
    monkeypatch,
    no_network,
    tmp_path,
    force_refresh,
):

    monkeypatch.setenv(mimedb.DUMP_ENV, str(tmp_path / 'local.sql'))

    assert mimedb.download.open(force_refresh = force_refresh) is None


@pytest.mark.parametrize('force_refresh', [False, True])
def test_without_local_dump_the_mirror_is_used(monkeypatch, force_refresh):

    calls = []
    monkeypatch.delenv(mimedb.DUMP_ENV, raising = False)
    monkeypatch.setattr(
        base,
        'download_and_open',
        lambda **kwargs: calls.append(kwargs),
    )

    mimedb.download.open(force_refresh = force_refresh)

    assert len(calls) == 1
    assert calls[0]['url'] == f'https://rescued.omnipathdb.org/{FILENAME}'
    assert calls[0]['force_download'] is force_refresh


def test_opening_does_not_decompress(monkeypatch, tmp_path):

    monkeypatch.delenv(mimedb.DUMP_ENV, raising = False)
    monkeypatch.setenv(settings.ENV['data_dir'], str(tmp_path))

    path = tmp_path / 'mimedb' / FILENAME
    path.parent.mkdir()
    path.write_bytes(gzip.compress(b'CREATE TABLE `invented` (`id` int);\n'))

    # ``read1`` and ``read`` are the ways to get data out of a gzip file.
    def read(*args, **kwargs):

        raise AssertionError('The dump was decompressed')

    monkeypatch.setattr(gzip.GzipFile, 'read', read)
    monkeypatch.setattr(gzip.GzipFile, 'read1', read)

    # The file exists, so the download manager does not request it.
    opener = mimedb.download.open()

    assert opener.path == str(path)
    assert opener.fileobj.tell() == 0
