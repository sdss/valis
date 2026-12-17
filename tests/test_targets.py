# encoding: utf-8
#

import json
from unittest.mock import Mock

import numpy as np
import pytest
from astropy.io import fits
from astropy.table import Table

from valis.db import queries
from valis.db.db import get_pw_db
from valis.main import app
from valis.routes import target as target_routes


FLUX = [1.5, 2.25, 3.125, 4.0]
WAVE = [4000.0, 4001.0, 4002.0, 4003.0]
IVAR = [0.5, 0.25, 0.125, 1.0]
MASK = [0, 1, 2, 1024]


def get_data(response):
    """check a response"""
    assert response.status_code == 200
    return response.json()


@pytest.mark.skip(reason="Skipping this test for now as CDS is unavailable")
@pytest.mark.timeout(60)
def test_resolve_target_name(client):
    """test we resolve a target name"""
    response = client.get("/target/resolve/name?name=MaNGA 7443-12701")
    data = get_data(response)
    assert data['coordinate']['value'] == [230.50745896, 43.53232817]
    assert data['coordinate']['unit'] == 'deg'
    assert data['name'] in ("LEDA 2223006", "2MASX J15220182+4331560")

@pytest.mark.skip(reason="Skipping this test for now as CDS is unavailable")
@pytest.mark.timeout(60)
def test_resolve_target_coord(client):
    """test we resolve a target coordinate"""
    response = client.get("/target/resolve/coord?coord=230.50745896&coord=43.53232817")
    data = get_data(response)
    assert len(data) == 3
    assert data[0]['main_id'] in ("LEDA 2223006", "2MASX J15220182+4331560")
    assert data[0]['ra'] == "15 22 01.7901"
    assert data[0]['dec'] == "+43 31 56.381"
    assert data[0]['distance_result']['value'] == 0
    assert data[0]['distance_result']['unit'] == 'arcsec'


def test_get_vacs(client, monkeypatch):
    rows = Table({
        "sdss_id": [101],
        "mjd": [59000],
        "plate": [100],
        "fiberid": [10],
        "map2madgics": [1],
        "rv_verr_sys_th": [0.1],
    })
    monkeypatch.setattr(target_routes, "get_madgic_rows", lambda sdss_id: rows)

    response = client.get("/target/vacs/101")
    data = get_data(response)

    assert response.status_code == 200
    assert data["apmadgics"][0]["sdss_id"] == 101
    assert data["apmadgics"][0]["rv_verr_sys_th"] == 0.1


def test_get_vacs_without_apmadgics_data(client, monkeypatch):
    def no_rows(sdss_id):
        raise ValueError(f"SDSS ID {sdss_id} not found")

    monkeypatch.setattr(target_routes, "get_madgic_rows", no_rows)

    response = client.get("/target/vacs/999")

    assert response.status_code == 200
    data = get_data(response)
    assert data == {}


def test_get_apmadgics_spectrum(client, monkeypatch):
    spectrum = {
        "flux": np.array([1.0, 2.0]),
        "wavelength": np.array([15000.0, 15001.0]),
        "unit_wavelength": "Angstrom",
        "unit_flux": "1e-17 erg / (Angstrom cm2 s)",
    }
    get_spectrum = Mock(return_value=spectrum)
    monkeypatch.setattr(target_routes, "get_madgic_spectrum", get_spectrum)

    response = client.get(
        "/target/apmadgics/101?magic_id=2&mjd=59001&plate=100&fiberid=11&star_prior=th"
    )

    assert response.status_code == 200
    data = get_data(response)
    assert data["flux"] == [1.0, 2.0]
    assert data["wavelength"] == [15000.0, 15001.0]
    get_spectrum.assert_called_once_with(
        sdss_id=101,
        magicid=2,
        mjd=59001,
        plate=100,
        fiberid=11,
        star_prior="th",
    )


@pytest.fixture()
def fake_speclite(tmp_path):
    """Write a fake BOSS specLite file; FITS tables are big-endian with strided columns"""
    path = tmp_path / "spec-fake.fits"
    primary = fits.PrimaryHDU(header=fits.Header([("PLATEID", 15000), ("MJD", 59146)]))
    cols = [
        fits.Column(name="FLUX", format="E", array=np.array(FLUX)),
        fits.Column(name="LOGLAM", format="D", array=np.log10(WAVE)),
        fits.Column(name="IVAR", format="E", array=np.array(IVAR)),
        fits.Column(name="OR_MASK", format="J", array=np.array(MASK)),
        fits.Column(name="MODEL", format="E", array=np.ones(len(FLUX))),
    ]
    fits.HDUList([primary, fits.BinTableHDU.from_columns(cols, name="COADD")]).writeto(path)
    return path


@pytest.fixture()
def mock_boss_db(monkeypatch, fake_speclite):
    """Mock the database lookups for a BOSS spectrum, pointing to the fake file"""

    async def no_db():
        return None

    app.dependency_overrides[get_pw_db] = no_db

    pipes = Mock(**{"dicts.return_value.first.return_value": {"boss": True}})
    monkeypatch.setattr(queries, "get_pipes", lambda sdss_id, release: pipes)
    monkeypatch.setattr(queries, "get_boss_target", lambda sdss_id, release: Mock(iterator=lambda: [{}]))
    monkeypatch.setattr(queries, "model_to_dict", lambda obj: obj)
    monkeypatch.setattr(queries, "build_boss_path", lambda row, release: str(fake_speclite))

    yield monkeypatch

    app.dependency_overrides.pop(get_pw_db, None)


def test_get_spectrum(client, mock_boss_db):
    response = client.get("/target/spectra/23326?product=specLite&ext=BOSS%2FAPO&release=DR19")
    data = get_data(response)

    assert len(data) == 1
    spec = data[0]
    assert set(spec) == {"header", "flux", "wavelength", "error", "mask"}

    # array values must survive the big-endian FITS -> native conversion
    assert json.loads(spec["flux"]) == FLUX
    assert json.loads(spec["error"]) == IVAR
    assert json.loads(spec["mask"]) == MASK
    assert json.loads(spec["wavelength"]) == pytest.approx(WAVE)

    header = json.loads(spec["header"])
    assert header["PLATEID"] == 15000
    assert header["MJD"] == 59146


def test_get_spectrum_no_file(client, mock_boss_db):
    mock_boss_db.setattr(queries, "build_boss_path", lambda row, release: "/does/not/exist.fits")

    response = client.get("/target/spectra/23327?product=specLite&release=DR19")

    assert get_data(response) == []


def test_get_spectrum_no_pipes(client, mock_boss_db):
    pipes = Mock(**{"dicts.return_value.first.return_value": None})
    mock_boss_db.setattr(queries, "get_pipes", lambda sdss_id, release: pipes)

    response = client.get("/target/spectra/23328?product=specLite&release=DR19")

    assert get_data(response) == []
