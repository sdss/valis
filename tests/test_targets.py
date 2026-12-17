# encoding: utf-8
#

import json
from functools import partial
from unittest.mock import Mock

import numpy as np
import pytest
from astropy.io import fits
from astropy.table import Table

from valis.db import queries
from valis.db.db import get_pw_db
from valis.main import app
from valis.routes import target as target_routes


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
    assert data["coordinate"]["value"] == [230.50745896, 43.53232817]
    assert data["coordinate"]["unit"] == "deg"
    assert data["name"] in ("LEDA 2223006", "2MASX J15220182+4331560")


@pytest.mark.skip(reason="Skipping this test for now as CDS is unavailable")
@pytest.mark.timeout(60)
def test_resolve_target_coord(client):
    """test we resolve a target coordinate"""
    response = client.get("/target/resolve/coord?coord=230.50745896&coord=43.53232817")
    data = get_data(response)
    assert len(data) == 3
    assert data[0]["main_id"] in ("LEDA 2223006", "2MASX J15220182+4331560")
    assert data[0]["ra"] == "15 22 01.7901"
    assert data[0]["dec"] == "+43 31 56.381"
    assert data[0]["distance_result"]["value"] == 0
    assert data[0]["distance_result"]["unit"] == "arcsec"


def test_get_vacs(client, monkeypatch):
    rows = Table(
        {
            "sdss_id": [101],
            "mjd": [59000],
            "plate": [100],
            "fiberid": [10],
            "map2madgics": [1],
            "rv_verr_sys_th": [0.1],
        }
    )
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

    response = client.get("/target/apmadgics/101?magic_id=2&mjd=59001&plate=100&fiberid=11&star_prior=th")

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


# Fake spectral files mimicking each supported product layout.  Files written
# by astropy are big-endian, and table columns are strided, as in real data.
# Each builder writes the file and returns the expected response arrays.

APOGEE_LOGWAVE = {"CRVAL1": 4.179, "CDELT1": 6e-06, "CRPIX1": 1, "CTYPE1": "LOG-LINEAR"}
NWAVE_APSTAR = 8575


def write_speclite(path, with_model=True):
    """BOSS specLite: one binary table, LOGLAM wavelengths"""
    wave = np.array([4000.0, 4001.0, 4002.0, 4003.0])
    exp = {
        "flux": np.array([1.5, 2.25, 3.125, 4.0]),
        "error": np.array([0.5, 0.25, 0.125, 1.0]),
        "mask": np.array([0, 1, 2, 1024]),
        "wavelength": wave,
    }
    cols = [
        fits.Column(name="FLUX", format="E", array=exp["flux"]),
        fits.Column(name="LOGLAM", format="D", array=np.log10(wave)),
        fits.Column(name="IVAR", format="E", array=exp["error"]),
        fits.Column(name="OR_MASK", format="J", array=exp["mask"]),
    ]
    if with_model:
        cols.append(fits.Column(name="MODEL", format="E", array=np.ones(len(wave))))
    primary = fits.PrimaryHDU(header=fits.Header([("PLATEID", 15000), ("MJD", 59146)]))
    fits.HDUList([primary, fits.BinTableHDU.from_columns(cols, name="COADD")]).writeto(path)
    return exp


def write_apstar(path):
    """APOGEE apStar: 2D (nvisit, nwave) images, wavelength from primary header WCS"""
    shape = (2, NWAVE_APSTAR)
    exp = {
        "flux": np.arange(np.prod(shape), dtype="f8").reshape(shape),
        "error": np.full(shape, 0.5),
        "mask": np.arange(np.prod(shape), dtype="i8").reshape(shape) % 7,
        "wavelength": 10 ** (APOGEE_LOGWAVE["CRVAL1"] + APOGEE_LOGWAVE["CDELT1"] * np.arange(NWAVE_APSTAR)),
    }
    primary = fits.PrimaryHDU(header=fits.Header(list(APOGEE_LOGWAVE.items())))
    hdus = [fits.ImageHDU(exp[k], name=n) for k, n in (("flux", "FLUX"), ("error", "ERROR"), ("mask", "MASK"))]
    fits.HDUList([primary, *hdus]).writeto(path)
    return exp


def write_apvisit(path):
    """APOGEE apVisit: (nchip, npix) images, wavelength image extension"""
    shape = (3, 6)
    exp = {
        "flux": np.arange(18, dtype="f4").reshape(shape),
        "error": np.full(shape, 0.25, dtype="f4"),
        "mask": np.arange(18, dtype="i2").reshape(shape),
        "wavelength": np.linspace(15100.0, 16900.0, 18).reshape(shape),
    }
    hdus = [
        fits.ImageHDU(exp[k], name=n)
        for k, n in (("flux", "FLUX"), ("error", "ERROR"), ("mask", "MASK"), ("wavelength", "WAVELENGTH"))
    ]
    fits.HDUList([fits.PrimaryHDU(), *hdus]).writeto(path)
    return exp


MWM_EXTS = ["BOSS/APO", "BOSS/LCO", "APOGEE/APO", "APOGEE/LCO"]


def _write_mwm(path, ext, visit):
    """Astra mwmStar/mwmVisit: one table HDU per instrument/site, with array-valued cells"""
    npix, nrow = 5, 3 if visit else 1
    shape = (nrow, npix)
    exp = {
        "flux": np.arange(nrow * npix, dtype="f4").reshape(shape) + 0.5,
        "error": np.full(shape, 2.0, dtype="f4"),
        "mask": np.arange(nrow * npix, dtype="f4").reshape(shape),
        "wavelength": 10 ** (np.arange(npix) * 1e-4 + 3.6),
    }
    hdus = [fits.PrimaryHDU()]
    for name in MWM_EXTS:
        if name != ext:
            # instruments with no data for this source are empty tables
            hdus.append(fits.BinTableHDU.from_columns([fits.Column(name="flux", format=f"{npix}E")], name=name))
            continue
        cols = [
            fits.Column(name="flux", format=f"{npix}E", array=exp["flux"]),
            fits.Column(name="ivar", format=f"{npix}E", array=exp["error"]),
            fits.Column(name="pixel_flags", format=f"{npix}E", array=exp["mask"]),
        ]
        if not visit:
            # mwmStar stores wavelength per row; mwmVisit derives it from header keys
            exp["wavelength"] = np.tile(exp["wavelength"], (nrow, 1))
            cols.append(fits.Column(name="wavelength", format=f"{npix}E", array=exp["wavelength"]))
        hdu = fits.BinTableHDU.from_columns(cols, name=name)
        hdu.header.update({"NPIXELS": npix, "CRVAL": 3.6, "CDELT": 1e-4})
        hdus.append(hdu)
    fits.HDUList(hdus).writeto(path)
    return exp


def write_mwmstar(path, ext):
    return _write_mwm(path, ext, visit=False)


def write_mwmvisit(path, ext):
    return _write_mwm(path, ext, visit=True)


@pytest.fixture()
def mock_spectrum_db(monkeypatch, tmp_path):
    """Mock the database lookups for all pipelines, pointing to a fake file at tmp_path"""
    path = tmp_path / "fake-spectrum.fits"

    async def no_db():
        return None

    app.dependency_overrides[get_pw_db] = no_db

    pipes = Mock(**{"dicts.return_value.first.return_value": {"pipeline": True}})
    target = Mock(iterator=lambda: [{}])
    monkeypatch.setattr(queries, "get_pipes", lambda sdss_id, release: pipes)
    monkeypatch.setattr(queries, "model_to_dict", lambda obj: obj)
    for pipe in ("boss", "apogee", "astra"):
        monkeypatch.setattr(queries, f"get_{pipe}_target", lambda sdss_id, release: target)
        monkeypatch.setattr(queries, f"build_{pipe}_path", lambda row, release: str(path))

    yield path

    app.dependency_overrides.pop(get_pw_db, None)


def assert_array(value, expected):
    """Assert a JSON-encoded response array matches the expected values"""
    arr = np.array(json.loads(value), dtype=float)
    assert arr.shape == expected.shape
    np.testing.assert_allclose(arr, expected, rtol=1e-6)


@pytest.mark.parametrize(
    "sdss_id, product, ext, release, writer",
    [
        (23326, "specLite", "BOSS/APO", "DR19", write_speclite),
        (23334, "specLite", None, "DR19", partial(write_speclite, with_model=False)),
        (23327, "specLite_coadd", None, "DR19", write_speclite),
        (23328, "apStar", None, "DR19", write_apstar),
        (23329, "apVisit", None, "IPL3", write_apvisit),
        (23330, "mwmStar", "APOGEE/APO", "DR19", write_mwmstar),
        (23331, "mwmStar", "BOSS/LCO", "IPL4", write_mwmstar),
        (23332, "mwmVisit", "APOGEE/LCO", "DR19", write_mwmvisit),
        (23333, "mwmVisit", "BOSS/APO", "IPL4", write_mwmvisit),
    ],
    ids=[
        "specLite",
        "specLite-no-model",
        "specLite_coadd",
        "apStar",
        "apVisit",
        "mwmStar-apogee",
        "mwmStar-boss",
        "mwmVisit-apogee",
        "mwmVisit-boss",
    ],
)
def test_get_spectrum(client, mock_spectrum_db, sdss_id, product, ext, release, writer):
    """values must survive the big-endian FITS -> native conversion for each file layout"""
    # BOSS/APOGEE files have a single spectral extension; ext only applies to astra files
    exp = writer(mock_spectrum_db, ext) if product.startswith("mwm") else writer(mock_spectrum_db)

    params = {"product": product, "release": release}
    if ext:
        params["ext"] = ext
    data = get_data(client.get(f"/target/spectra/{sdss_id}", params=params))

    assert len(data) == 1
    spec = data[0]
    assert set(spec) == {"header", "flux", "wavelength", "error", "mask"}
    for key in ("flux", "error", "mask", "wavelength"):
        assert_array(spec[key], exp[key])
    assert isinstance(json.loads(spec["header"]), dict)


def test_get_spectrum_header(client, mock_spectrum_db):
    write_speclite(mock_spectrum_db)

    data = get_data(client.get("/target/spectra/23340", params={"product": "specLite", "release": "DR19"}))

    header = json.loads(data[0]["header"])
    assert header["PLATEID"] == 15000
    assert header["MJD"] == 59146


def test_get_spectrum_no_file(client, mock_spectrum_db):
    response = client.get("/target/spectra/23341?product=specLite&release=DR19")

    assert get_data(response) == []


def test_get_spectrum_no_pipes(client, mock_spectrum_db, monkeypatch):
    write_speclite(mock_spectrum_db)
    pipes = Mock(**{"dicts.return_value.first.return_value": None})
    monkeypatch.setattr(queries, "get_pipes", lambda sdss_id, release: pipes)

    response = client.get("/target/spectra/23342?product=specLite&release=DR19")

    assert get_data(response) == []
