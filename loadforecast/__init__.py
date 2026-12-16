"""Core load-forecasting package for the Load Forecast agent (TimeBase, 24 h hourly)."""

from .model import TimeBase, TimeBaseConfig
from .predictor import LoadForecaster, forecast

__all__ = ["TimeBase", "TimeBaseConfig", "LoadForecaster", "forecast"]
