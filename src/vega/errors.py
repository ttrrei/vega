"""Stable error hierarchy for Vega."""

from __future__ import annotations


class VegaError(Exception):
    """Base exception carrying a stable machine-readable error code."""

    code: str = "VegaError"

    def __init__(self, message: str = "", *, code: str | None = None) -> None:
        self.code = code or self.__class__.code or self.__class__.__name__
        super().__init__(message)


# config
class RealHomeInTests(VegaError):
    code = "RealHomeInTests"


# data
class MissingColumns(VegaError):
    code = "MissingColumns"


class PARExpired(VegaError):
    code = "PARExpired"


class CorruptRow(VegaError):
    code = "CorruptRow"


class DataIdOutdated(VegaError):
    """The published ingest summary predates the current data-id format."""

    code = "DataIdOutdated"


# store
class HoldoutLocked(VegaError):
    code = "HoldoutLocked"


class PrepLocked(VegaError):
    code = "PrepLocked"


class NoData(VegaError):
    code = "NoData"


# features
class AdmitRejected(VegaError):
    code = "AdmitRejected"

    def __init__(self, reason: str, message: str | None = None) -> None:
        self.reason = reason
        super().__init__(message or reason)


class BuildBusy(VegaError):
    code = "BuildBusy"


class FeaturesBuilding(VegaError):
    code = "FeaturesBuilding"


class FeaturesChanged(VegaError):
    code = "FeaturesChanged"


class FeaturesStale(VegaError):
    code = "FeaturesStale"


class PartialBuild(VegaError):
    code = "PartialBuild"


class DuplicateFeature(VegaError):
    code = "DuplicateFeature"


class UnsupportedTimeframe(VegaError):
    code = "UnsupportedTimeframe"


class FeatureSourceUnsupported(VegaError):
    code = "FeatureSourceUnsupported"


# strategy (schema / compiler)
class StrategyError(VegaError):
    """Strategy parse or compile error carrying a YAML node path."""

    def __init__(self, message: str = "", *, path: str = "", code: str | None = None) -> None:
        self.path = path
        super().__init__(message, code=code)


class YamlRejected(StrategyError):
    code = "YamlRejected"


class UnknownKey(StrategyError):
    code = "UnknownKey"


class ForbiddenField(StrategyError):
    code = "ForbiddenField"


class UnknownFeature(StrategyError):
    code = "UnknownFeature"


class MissingExit(StrategyError):
    code = "MissingExit"


class OrphanExit(StrategyError):
    code = "OrphanExit"


class MissingHypothesis(StrategyError):
    code = "MissingHypothesis"


class UnitMismatch(StrategyError):
    code = "UnitMismatch"


class BadOp(StrategyError):
    code = "BadOp"


class Missing1h(StrategyError):
    code = "Missing1h"


# engine
class UnsortedBars(VegaError):
    code = "UnsortedBars"


class BadSignal(VegaError):
    code = "BadSignal"


class DuplicateTime(VegaError):
    code = "DuplicateTime"


class MissingQuoteColumns(VegaError):
    code = "MissingQuoteColumns"


class BadPrice(VegaError):
    code = "BadPrice"


class LengthMismatch(VegaError):
    code = "LengthMismatch"


# runs / lessons
class UnknownRun(VegaError):
    code = "UnknownRun"


class UnknownLesson(VegaError):
    code = "UnknownLesson"


class LessonNotOpen(VegaError):
    code = "LessonNotOpen"


class WrongSplit(VegaError):
    code = "WrongSplit"
