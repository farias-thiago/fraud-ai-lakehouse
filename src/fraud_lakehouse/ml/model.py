"""MLflow pyfunc wrapper around the LightGBM booster.

The pipeline calls this model through mlflow.pyfunc.spark_udf. For every row it returns the fraud score and
the three features that pushed the score up the most (LightGBM `pred_contrib`, i.e. TreeSHAP values).
Those reasons are what the LLM triage step receives later, so its explanation is grounded in the model.
"""

import json

import mlflow.pyfunc
import numpy as np
import pandas as pd

from fraud_lakehouse.ml.features import SCORED_TYPES, prepare

TOP_REASONS = 3


def top_reasons(contribs: np.ndarray, values: pd.DataFrame, k: int = TOP_REASONS) -> list[str]:
    """JSON list of the k features with the largest positive contribution, with the feature value."""
    names = list(values.columns)
    out = []
    for i in range(contribs.shape[0]):
        row = contribs[i, : len(names)]  # last column of pred_contrib is the bias term
        order = np.argsort(-row)[:k]
        reasons = [
            {
                "feature": names[j],
                "value": _jsonable(values.iat[i, j]),
                "contribution": round(float(row[j]), 4),
            }
            for j in order
            if row[j] > 0
        ]
        out.append(json.dumps(reasons))
    return out


def _jsonable(v):
    if v is None or (isinstance(v, float) and np.isnan(v)):
        return None
    return round(float(v), 4)


class FraudModel(mlflow.pyfunc.PythonModel):
    def __init__(self, features: list[str]):
        self.features = features

    def load_context(self, context):
        import lightgbm as lgb

        self.booster = lgb.Booster(model_file=context.artifacts["booster"])

    def predict(self, context, model_input: pd.DataFrame, params=None) -> pd.DataFrame:
        x = prepare(model_input, self.features)
        scored = model_input["type"].isin(SCORED_TYPES).to_numpy()
        score = np.zeros(len(x))
        reasons = np.full(len(x), json.dumps([{"feature": "type_not_scored"}]), dtype=object)
        if scored.any():
            xs = x[scored]
            score[scored] = self.booster.predict(xs)
            reasons[scored] = top_reasons(self.booster.predict(xs, pred_contrib=True), xs)
        return pd.DataFrame({"score": score, "top_reasons": reasons})
