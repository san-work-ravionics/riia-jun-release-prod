"""The one data split every model uses (``data_splits:`` in config/base.yaml).

train: up to ``train_end``; test: ``test_start``..``test_end`` (results and fine-tuning);
validation: ``validation_start``..``validation_end`` (never used while building a model).
"""
from __future__ import annotations

import pandas as pd

from rita.config import get_settings


def date_split(df: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """(train, seed selection, test) of a date-indexed frame.

    Seeds are selected on the training period, so test data never chooses a model.
    """
    s = get_settings().data_splits
    train = df[df.index <= pd.Timestamp(s.train_end)]
    test = df[(df.index >= pd.Timestamp(s.test_start)) & (df.index <= pd.Timestamp(s.test_end))]
    if train.empty:
        raise ValueError(f"no data on or before {s.train_end}: the model cannot be trained")
    if test.empty:
        raise ValueError(f"no data from {s.test_start} to {s.test_end}: the model cannot be tested")
    return train, train, test


def validation_frame(df: pd.DataFrame) -> pd.DataFrame:
    s = get_settings().data_splits
    return df[(df.index >= pd.Timestamp(s.validation_start)) & (df.index <= pd.Timestamp(s.validation_end))]
