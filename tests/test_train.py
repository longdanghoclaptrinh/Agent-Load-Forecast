import numpy as np
import pandas as pd

from loadforecast.data import prepare
from loadforecast.model import TimeBase, TimeBaseConfig
from loadforecast.predictor import LoadForecaster
from loadforecast.train import TrainSettings, grid_search, save_artifact


def test_training_pipeline_end_to_end(tmp_path):
    # Synthetic daily pattern + noise: training should learn it well and save a loadable artifact.
    rng = np.random.default_rng(0)
    n = 24 * 120
    t = np.arange(n)
    values = 1000 + 200 * np.sin(2 * np.pi * t / 24) + rng.normal(0, 10, n)
    series = pd.Series(values, index=pd.date_range("2021-01-01", periods=n, freq="h"))

    cfg = TimeBaseConfig(seq_len=240, pred_len=24)
    data = prepare(series, cfg.seq_len, cfg.pred_len)
    run, log = grid_search(cfg, data, orth_grid=[0.0, 0.1], lr_grid=[0.02],
                           base=TrainSettings(epochs=5), verbose=False)
    assert len(log) == 2 and run.best_val_mse < 0.05

    path = tmp_path / "m.pt"
    save_artifact(path, cfg, data, run, {"model": "TimeBase", "unit": "MW"})
    fc = LoadForecaster.load(path)
    pred = fc.predict(values[-240:])
    true_next = 1000 + 200 * np.sin(2 * np.pi * np.arange(n, n + 24) / 24)
    assert np.mean(np.abs(pred - true_next)) < 30
