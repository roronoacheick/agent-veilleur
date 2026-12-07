"""Pipeline de sobriété : on filtre au maximum avant tout traitement coûteux."""

from veilleur.pipeline.runner import Pipeline, RunReport, ScoredCandidate

__all__ = ["Pipeline", "RunReport", "ScoredCandidate"]
