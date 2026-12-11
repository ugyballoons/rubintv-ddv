"""Local development worker for rubintv-ddv.

Builds the small sqlite consdb that rubintv_analysis_service's test suite uses
and connects it to a mock broker (scripts/mock_server.py) as a worker, so the
web app can be developed without a real consdb, Butler, or credentials.

Usage (with the analysis service checked out beside this repo and its conda env active):

    python scripts/mock_server.py -p 9925          # in rubintv_analysis_service
    python scripts/dev_worker.py                   # here
    npm run dev                                    # here, with .env pointing at port 9925

Select the instrument "testdb" in the app.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import pathlib
import sys
import tempfile

import sqlalchemy
import yaml

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parent
DEFAULT_SERVICE = REPO.parent / "rubintv_analysis_service"


def _shim_afw_if_missing() -> None:
    """`load instrument` imports lsst.afw.cameraGeom unconditionally, but only uses it
    when the instrument has a camera. testdb has none, so a stub keeps the dev env
    free of the full LSST stack. (Upstream fix: move that import under `if camera`.)"""
    try:
        import lsst.afw.cameraGeom  # noqa: F401
        return
    except ImportError:
        pass
    import types

    afw = types.ModuleType("lsst.afw")
    camera_geom = types.ModuleType("lsst.afw.cameraGeom")
    camera_geom.FOCAL_PLANE = None  # type: ignore[attr-defined]
    afw.cameraGeom = camera_geom  # type: ignore[attr-defined]
    sys.modules["lsst.afw"] = afw
    sys.modules["lsst.afw.cameraGeom"] = camera_geom
    logging.getLogger(__name__).warning("lsst.afw not installed; stubbed lsst.afw.cameraGeom for testdb")


def insert_ccd_rows(cursor, table: dict, detectors: list[dict], n_exposures: int, rng) -> None:
    """One row per (exposure, detector): a smooth radial pattern over the focal plane plus
    per-exposure seeing and per-detector offsets, so the focal-plane chart has structure."""
    if not detectors or n_exposures == 0:
        return
    centres = []
    for d in detectors:
        xs = [c[0] for c in d["corners"]]
        ys = [c[1] for c in d["corners"]]
        centres.append((d["id"], (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2))
    r_max = max((cx * cx + cy * cy) ** 0.5 for _, cx, cy in centres) or 1.0
    det_offset = {did: rng.normal(0, 0.05) for did, _, _ in centres}
    rows = []
    ccd_id = 1
    for exposure_id in range(1, n_exposures + 1):
        seeing = 0.6 + 0.4 * abs(rng.normal(0, 1))
        sky = 300 + 150 * rng.random()
        for did, cx, cy in centres:
            r = (cx * cx + cy * cy) ** 0.5 / r_max
            psf = seeing * (1 + 0.35 * r * r) + det_offset[did] + rng.normal(0, 0.02)
            bg = sky * (1 - 0.15 * r) + rng.normal(0, 5)
            zp = 27.0 - 0.2 * r + rng.normal(0, 0.01)
            rows.append((ccd_id, exposure_id, did, round(psf, 4), round(bg, 2), round(zp, 4)))
            ccd_id += 1
    cursor.executemany(f"INSERT INTO {table['name']} VALUES(?, ?, ?, ?, ?, ?);", rows)


def load_detectors(path: str) -> list[dict]:
    """Detector geometry from a saved workspace's instrument block, or []."""
    if not path:
        return []
    try:
        with open(path) as f:
            return json.load(f)["instrument"]["detectors"]
    except (OSError, KeyError, ValueError) as e:
        logging.getLogger(__name__).warning("No detector geometry loaded from %s: %s", path, e)
        return []


def populate_synthetic(
    schema: dict, db_filename: str, n_rows: int, seed: int, detectors: list[dict] | None = None, ccd_exposures: int = 0
) -> None:
    """Fill the test schema's tables with n_rows plausible exposures.

    Same tables and column types as the 10-row fixture, so joins and the
    day_obs/seq_num data ids work unchanged. exposure_id == visit_id so the
    exposure <-> visit1_quicklook join matches every row.
    """
    import sqlite3

    import numpy as np
    from astropy.time import Time

    sys.path.insert(0, str(pathlib.Path(schema["_tests_dir"])))
    from utils import create_table  # noqa: E402

    rng = np.random.default_rng(seed)
    nights = max(1, min(30, n_rows // 500))
    per_night = -(-n_rows // nights)  # ceil
    first_night = Time("2025-11-01T00:00:00", scale="utc")
    filters = ["u", "g", "r", "i", "z", "y"]

    ids = np.arange(1, n_rows + 1)
    night_index = (ids - 1) // per_night
    seq_num = (ids - 1) % per_night
    night_mjd = first_night.mjd + night_index
    # consdb stores day_obs as an int YYYYMMDD; the service filters on that int. The
    # schema declares it as a date (TEXT in sqlite), and sqlite's TEXT affinity makes
    # `day_obs = 20251103` still match a stored "20251103".
    day_obs = [int(Time(m, format="mjd").strftime("%Y%m%d")) for m in np.unique(night_mjd)]
    day_obs_col = [day_obs[i] for i in night_index]
    # Start times: one exposure every ~40 s through the night, with jitter
    obs_start_mjd = night_mjd + (seq_num * 40.0 + rng.normal(0, 3, n_rows)) / 86400.0 + 0.05
    obs_start = [Time(m, format="mjd").iso for m in obs_start_mjd]
    # A survey-like sky distribution: a few dense fields plus a scattered background
    field_ra = rng.uniform(0, 360, 6)
    field_dec = rng.uniform(-70, 10, 6)
    which = rng.integers(0, 6, n_rows)
    scatter = rng.random(n_rows) < 0.25
    ra = np.where(scatter, rng.uniform(0, 360, n_rows), (field_ra[which] + rng.normal(0, 1.5, n_rows)) % 360)
    dec = np.where(scatter, rng.uniform(-88, 30, n_rows), np.clip(field_dec[which] + rng.normal(0, 1.5, n_rows), -89, 30))
    physical_filter = [f"LSST {filters[i]}-band" for i in rng.integers(0, 6, n_rows)]
    exp_time = rng.choice([15.0, 30.0, 30.0, 30.0, 60.0], n_rows)

    generators = {
        "exposure_id": lambda: ids.tolist(),
        "visit_id": lambda: ids.tolist(),
        "seq_num": lambda: seq_num.tolist(),
        "day_obs": lambda: day_obs_col,
        "ra": lambda: ra.round(6).tolist(),
        "dec": lambda: dec.round(6).tolist(),
        "physical_filter": lambda: physical_filter,
        "obs_start": lambda: obs_start,
        "obs_start_mjd": lambda: obs_start_mjd.round(8).tolist(),
        "exp_time": lambda: exp_time.tolist(),
    }

    connection = sqlite3.connect(db_filename)
    cursor = connection.cursor()
    for table in schema["tables"]:
        create_table(cursor, table["name"], table["columns"])
        if table["name"] == "ccdexposure":
            insert_ccd_rows(cursor, table, detectors or [], min(ccd_exposures, n_rows), rng)
            continue
        columns = []
        for col in table["columns"]:
            gen = generators.get(col["name"])
            columns.append(gen() if gen else [None] * n_rows)
        placeholders = ", ".join("?" for _ in columns)
        cursor.executemany(f"INSERT INTO {table['name']} VALUES({placeholders});", zip(*columns))
    connection.commit()
    cursor.close()
    connection.close()


RECIPE_TABLE = "_ddv_dev_recipe"


def stored_recipe(db_filename: str) -> str | None:
    """The recipe a kept database was built from, or None if there is no usable database."""
    import sqlite3

    if not os.path.exists(db_filename) or os.path.getsize(db_filename) == 0:
        return None
    try:
        connection = sqlite3.connect(db_filename)
        try:
            row = connection.execute(f"SELECT recipe FROM {RECIPE_TABLE}").fetchone()
        finally:
            connection.close()
    except sqlite3.Error:
        return None
    return row[0] if row else None


def store_recipe(db_filename: str, recipe: str) -> None:
    """Written last, so a build that was interrupted is not mistaken for a finished one."""
    import sqlite3

    connection = sqlite3.connect(db_filename)
    with connection:
        connection.execute(f"CREATE TABLE {RECIPE_TABLE} (recipe TEXT)")
        connection.execute(f"INSERT INTO {RECIPE_TABLE} VALUES (?)", (recipe,))
    connection.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("-a", "--address", default="localhost", help="Mock broker address")
    parser.add_argument("-p", "--port", default=9925, type=int, help="Mock broker port")
    parser.add_argument("--path", default="/ws/worker", help="Worker endpoint path on the broker")
    parser.add_argument(
        "--service",
        default=str(DEFAULT_SERVICE),
        help="Path to a rubintv_analysis_service checkout (for tests/schema.yaml, joins.yaml, utils.py)",
    )
    parser.add_argument("--user-path", default=str(REPO / ".dev-user"), help="Directory for saved workspaces")
    parser.add_argument(
        "--rows",
        type=int,
        default=0,
        help="Generate this many synthetic exposures per table instead of the 10-row test fixture "
        "(e.g. 100000 for the large-scatter spike)",
    )
    parser.add_argument("--seed", type=int, default=0, help="Random seed for synthetic data")
    parser.add_argument(
        "--detectors",
        default=str(REPO / "test" / "fixtures" / "example_saved_workspace.json"),
        help="Saved workspace whose instrument.detectors give the focal-plane geometry served for testdb "
        "(LSSTCam by default); '' to serve none",
    )
    parser.add_argument(
        "--ccd-exposures",
        type=int,
        default=600,
        help="How many of the synthetic exposures get one ccdexposure row per detector (focal plane data)",
    )
    parser.add_argument(
        "--db",
        default="",
        help="Keep the sqlite database in this file and reuse it on the next start, instead of "
        "building a temporary one each time. It is rebuilt when --rows, --seed, --ccd-exposures or "
        "the detector geometry differ from what the file was made with; delete it to start afresh",
    )
    parser.add_argument("--log", default="INFO")
    args = parser.parse_args()

    logging.basicConfig(level=getattr(logging, args.log.upper()))
    service = pathlib.Path(args.service)
    tests_dir = service / "tests"
    if not (tests_dir / "schema.yaml").exists():
        sys.exit(f"Cannot find {tests_dir / 'schema.yaml'}; pass --service")

    sys.path.insert(0, str(tests_dir))
    from utils import create_database  # noqa: E402  (rubintv_analysis_service/tests/utils.py)

    _shim_afw_if_missing()

    from lsst.rubintv.analysis.service.data import DataCenter
    from lsst.rubintv.analysis.service.database import ConsDbSchema
    from lsst.rubintv.analysis.service.worker import Worker

    with open(tests_dir / "schema.yaml") as f:
        schema = yaml.safe_load(f)
    # sqlite has no schema names; the test suite does the same.
    schema["name"] = None
    schema["_tests_dir"] = str(tests_dir)
    with open(tests_dir / "joins.yaml") as f:
        joins = yaml.safe_load(f)["joins"]

    detectors = load_detectors(args.detectors)
    if args.rows > 0 and detectors:
        # A CCD-level table like consdb's ccdexposure, joined to exposure on exposure_id,
        # so focal-plane requests (ccdexposure.<value> + ccdexposure.detector) work.
        schema["tables"].append(
            {
                "name": "ccdexposure",
                "index_columns": ["ccdexposure_id"],
                "columns": [
                    {"name": "ccdexposure_id", "datatype": "long", "description": "Unique CCD exposure id"},
                    {"name": "exposure_id", "datatype": "long", "description": "Exposure id"},
                    {"name": "detector", "datatype": "int", "description": "Detector id"},
                    {"name": "psf_sigma_median", "datatype": "double", "unit": "pixel", "description": "Median PSF sigma"},
                    {"name": "sky_bg_median", "datatype": "double", "unit": "adu", "description": "Median sky background"},
                    {"name": "zero_point_median", "datatype": "double", "unit": "mag", "description": "Median zero point"},
                ],
            }
        )
        joins.append({"type": "inner", "matches": {"exposure": ["exposure_id"], "ccdexposure": ["exposure_id"]}})

    # What the data is made from. A kept database is reused only while this matches.
    recipe = json.dumps(
        {
            "rows": args.rows,
            "seed": args.seed,
            "ccd_exposures": args.ccd_exposures if detectors else 0,
            "detectors": len(detectors),
            "tables": [t["name"] for t in schema["tables"]],
        },
        sort_keys=True,
    )
    if args.db:
        db_filename = str(pathlib.Path(args.db).expanduser().resolve())
        os.makedirs(os.path.dirname(db_filename), exist_ok=True)
    else:
        db_file = tempfile.NamedTemporaryFile(prefix="ddv-testdb-", suffix=".sqlite", delete=False)
        db_file.close()
        db_filename = db_file.name
    if args.db and stored_recipe(db_filename) == recipe:
        logging.getLogger(__name__).info("Reusing the database in %s", db_filename)
    else:
        if args.db and os.path.exists(db_filename):
            logging.getLogger(__name__).info("Rebuilding %s: it was made with different options", db_filename)
            os.remove(db_filename)
        if args.rows > 0:
            populate_synthetic(schema, db_filename, args.rows, args.seed, detectors, args.ccd_exposures)
        else:
            create_database(schema, db_filename)
        store_recipe(db_filename, recipe)
    engine = sqlalchemy.create_engine("sqlite:///" + db_filename)
    database = ConsDbSchema(schema=schema, engine=engine, join_templates=joins)

    os.makedirs(args.user_path, exist_ok=True)
    data_center = DataCenter(schemas={"testdb": database}, user_path=args.user_path)

    if detectors:
        # testdb has no camera in the service; serve the fixture's geometry instead.
        from lsst.rubintv.analysis.service.commands.db import LoadInstrumentCommand

        original = LoadInstrumentCommand.build_contents

        def build_contents(self, dc):  # type: ignore[no-untyped-def]
            if self.instrument.lower() != "testdb":
                raise RuntimeError(
                    f"This is the synthetic dev worker: it serves only the 'testdb' instrument, not "
                    f"{self.instrument!r}. Point the app at the broker with the real analysis service."
                )
            result = original(self, dc)
            if not result.get("detectors"):
                result["detectors"] = detectors
            return result

        LoadInstrumentCommand.build_contents = build_contents  # type: ignore[method-assign]

    schema.pop("_tests_dir", None)
    logging.getLogger(__name__).info(
        "testdb ready at %s (%s rows); connecting to ws://%s:%s%s", db_filename, args.rows or 10, args.address, args.port, args.path
    )
    Worker(address=args.address, port=args.port, data_center=data_center, path=args.path).run()


if __name__ == "__main__":
    main()
