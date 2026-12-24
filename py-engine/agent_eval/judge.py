"""Run in the separate eval venv, consuming only sanitized cases via stdin."""
import json
import sys
from importlib.metadata import version

from pydantic_evals import Case, Dataset
from pydantic_evals.evaluators import Evaluator, EvaluatorContext

from metrics import score


class Business(Evaluator):
    def evaluate(self, ctx: EvaluatorContext):
        return score(ctx.expected_output, ctx.output)


def evaluate(snapshot):
    result = {"framework": "pydantic-evals==" + version("pydantic-evals")}
    cases = [Case(name=k, inputs=k, expected_output=v) for k, v in snapshot["spec"].items()]
    dataset = Dataset(name="SonarCAD", cases=cases, evaluators=[Business()])
    for side in ("before", "after"):
        rows = snapshot["outputs"][side]
        if set(rows) != set(snapshot["spec"]):
            raise ValueError("缺少成对结果")
        report = dataset.evaluate_sync(lambda name: rows[name], name=side,
                                       max_concurrency=1, progress=False)
        if report.failures or any(r.evaluator_failures for r in report.cases) or len(report.cases) != len(cases):
            raise ValueError(f"{side}: 无法完整评分")
        result[side] = {r.name: {k: v.value for k, v in (r.scores | r.assertions).items()}
                        for r in report.cases}
    return result


if __name__ == "__main__":
    json.dump(evaluate(json.load(sys.stdin)), sys.stdout, ensure_ascii=False, allow_nan=False)
