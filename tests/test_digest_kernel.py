"""T2: sha256_dataframe with the etf_kernels.csv_rows body gives the digest of the replaced Python body (the oracle)."""

import hashlib
import os
from datetime import date

import numpy as np
import pandas as pd
import pytest

from etf_cockpit.data import provenance
from etf_cockpit.data.provenance import sha256_dataframe

_CSV_SPECIAL = (",", '"', "\n", "\r")


def _python_digest(frame: pd.DataFrame, chunk_rows: int = 500_000) -> str:
    """The replaced pure-Python body of sha256_dataframe."""
    if frame.empty:
        return hashlib.sha256(b"empty").hexdigest()
    if not (frame.columns.is_unique and all(isinstance(name, str) for name in frame.columns)):
        stable = frame.copy()
        for column in stable.columns:
            stable[column] = stable[column].astype(str)
        return hashlib.sha256(stable.sort_index(axis=1).to_csv(index=False).encode("utf-8")).hexdigest()
    columns = sorted(frame.columns)
    digest = hashlib.sha256(frame.iloc[0:0][columns].to_csv(index=False).encode("utf-8"))
    whole = {}
    for name in columns:
        if frame[name].dtype.kind in "iubMm":
            codes, uniques = pd.factorize(frame[name], use_na_sentinel=False)
            first = np.empty(len(uniques), dtype=np.intp)
            first[codes[::-1]] = np.arange(len(codes) - 1, -1, -1)
            whole[name] = codes, frame[name].iloc[first].astype(str).to_numpy(object)
    for start in range(0, len(frame), chunk_rows):
        stop = start + chunk_rows
        texts = [whole[name][1][whole[name][0][start:stop]] if name in whole
                 else frame[name].iloc[start:stop].astype(str).to_numpy(object) for name in columns]
        if any(text == "" or any(char in text for char in _CSV_SPECIAL) for values in texts for text in pd.unique(values)):
            chunk = pd.DataFrame(dict(zip(columns, texts))).to_csv(index=False, header=False)
        else:
            chunk = os.linesep.join(map(",".join, zip(*texts))) + os.linesep
        digest.update(chunk.encode("utf-8"))
    return digest.hexdigest()


def _floats() -> np.ndarray:
    """Edge floats, every power of two with its neighbours, tie-prone short mantissas and random bit patterns."""
    rng = np.random.default_rng(7)
    powers = np.ldexp(1.0, np.arange(-1074, 1024))
    short = np.ldexp(rng.integers(1, 2**12, 20_000).astype(float), rng.integers(-1074, 1012, 20_000))
    bits = rng.integers(0, 2**63, 50_000, dtype=np.int64).view(np.float64)
    edge = np.array([0.0, -0.0, 1e16, 1e-5, 1e-4, 0.1 + 0.2, 5e-324, 2.2250738585072014e-308, 1e15, 9999999999999998.0,
                     1.7976931348623157e308, np.nan, np.inf, -np.inf, 2.0**49 + 0.25, 2.0**49 + 0.75, 123456.789, -12.5])
    magnitudes = rng.standard_normal(20_000) * 10.0 ** rng.integers(-30, 30, 20_000)
    values = np.concatenate([edge, powers, np.nextafter(powers, 0), np.nextafter(powers, np.inf), short, bits, magnitudes])
    return np.concatenate([values, -values])


def _probes() -> dict[str, pd.DataFrame]:
    index = np.arange(41)
    stamps = pd.to_datetime("2024-01-01") + pd.to_timedelta(index % 3, unit="D")
    floats = _floats()
    return {
        "float64": pd.DataFrame({"x": floats}),
        "int64": pd.DataFrame({"i": np.array([np.iinfo(np.int64).min, np.iinfo(np.int64).max, 0, -1, 1] * 9, dtype=np.int64)}),
        "nullable": pd.DataFrame({"n": pd.array([None, 1, -2**62] * 5, dtype="Int64"),
                                  "f": pd.array([None, 0.1, -0.0, 1e16, 3.0] * 3, dtype="Float64")}),
        "bool": pd.DataFrame({"b": index % 3 == 0}),
        "dates_only": pd.DataFrame({"d": stamps, "o": [date(2024, 1, 1 + i % 3) for i in index]}),
        "with_time": pd.DataFrame({"t": stamps + pd.to_timedelta(index % 2, unit="h")}),
        "tz": pd.DataFrame({"z": stamps.tz_localize("UTC") + pd.Timedelta(hours=23, minutes=59, seconds=59)}),
        "nat": pd.DataFrame({"t": pd.Series(stamps).where(index % 4 != 0), "o": [None, date(2024, 1, 2)] * 20 + [None]}),
        "text": pd.DataFrame({"s": [f"t{i % 5}" for i in index], "n": [None if i % 7 == 0 else "x" for i in index]}),
        "comma": pd.DataFrame({"s": ["a,b", "c"] * 3, "v": [1.0] * 6}),
        "quote": pd.DataFrame({"s": ['say "x"', "c"] * 3, "v": [1.0] * 6}),
        "cr_lf": pd.DataFrame({"s": ["cr\rx", "line\nbreak", "c"] * 2, "v": [1.0] * 6}),
        "empty_string": pd.DataFrame({"s": ["", "c"] * 3, "v": [1.0] * 6}),
        "mixed_object": pd.DataFrame({"m": pd.Series([[None, np.nan, 1, True, 1.0, "x"][i % 6] for i in index], dtype=object)}),
        "categorical": pd.DataFrame({"c": pd.Categorical([["b", "a", None][i % 3] for i in index])}),
        "string_dtype": pd.DataFrame({"s": pd.array([None if i % 7 == 0 else f"t{i % 3}" for i in index], dtype="string")}),
        "non_unique_names": pd.DataFrame([[1.0, 2.0], [3.0, 4.0]], columns=["a", "a"]),
        "non_str_names": pd.DataFrame({1: [0.1, 0.2], 0: [1, 2]}),
        "empty": pd.DataFrame({"x": pd.Series([], dtype=float)}),
        "one_row": pd.DataFrame({"x": [0.1], "i": [3], "s": ["a"], "d": pd.to_datetime(["2024-01-01"])}),
        "uint_int32_float32": pd.DataFrame({"u": np.arange(5, dtype=np.uint64), "i": np.arange(5, dtype=np.int32),
                                            "f": np.array([0.1, 1e-5, np.nan, 1e16, -0.0], dtype=np.float32)}),
    }


@pytest.mark.parametrize("name", list(_probes()))
def test_kernel_digest_equals_the_python_body(name):
    frame = _probes()[name]
    assert sha256_dataframe(frame) == _python_digest(frame)


def test_kernel_digest_equals_the_python_body_over_chunk_boundaries(monkeypatch):
    rng = np.random.default_rng(3)
    stamps = pd.Timestamp("2024-01-01") + pd.to_timedelta(np.arange(23) % 4, unit="D")
    frame = pd.DataFrame({"x": rng.standard_normal(23), "i": rng.integers(-9, 9, 23), "id": [f"E{i % 3}" for i in range(23)],
                          "d": stamps, "o": [date(2024, 1, 1 + i % 2) for i in range(23)],
                          "s": ["a,b" if i == 21 else "s" for i in range(23)]})
    frame.loc[22, "d"] = pd.Timestamp("2024-01-05 00:00:01")  # the last chunk sets the text of the whole column
    for rows in (4, 7, 22, 23):
        monkeypatch.setattr(provenance, "_DIGEST_CHUNK_ROWS", rows)
        assert sha256_dataframe(frame) == _python_digest(frame, rows)

