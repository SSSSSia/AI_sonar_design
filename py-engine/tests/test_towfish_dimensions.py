from agents.a3_cad.towfish_dimensions import apply_dimensions
from agents.a4_validation.semantics import SEMANTIC_CHECKERS

FACES = [
    dict(radius=58, inner=False, x0=0, x1=800),
    dict(radius=28, inner=False, x0=-80, x1=-55),
    dict(radius=17, inner=True, x0=-80, x1=-71),
]


def test_real_discrepancy_is_not_hidden():
    param = dict(id="P-003", name="主体耐压段外径", unit="mm", value=130)
    features = [dict(linked_param_id="P-003", geometry={"linked_dim": "x"})]
    result = apply_dimensions([param], features, None, FACES)
    entry = result["objects"][0]["params"][0]
    assert entry["measured_mm"] == 116
    assert SEMANTIC_CHECKERS["diameter"](param, entry, 2)["verdict"] == "violation"
    assert features[0]["linked_param_id"] is None


def test_outer_and_bore_and_missing_evidence():
    params = [dict(id="A", name="拖曳环外径"), dict(id="B", name="拖曳环内半径")]
    results = apply_dimensions(params, [], None, FACES)
    assert [o["params"][0]["measured_mm"] for o in results["objects"]] == [56, 17]
    for rows in ([], FACES[:2], FACES + FACES[:1]):
        missing = apply_dimensions(params, [], results, rows)
        assert len(missing["objects"]) == 2
        assert all(o["status"] == "unmatched" and o["params"][0]["measured_mm"] is None
                   for o in missing["objects"])

def test_pair_of_end_faces_and_occluded_ring():
    ends = [[880, 880, -5, 5, -5, 5], [-85, -85, -8, 8, -8, 8],
            [300, 525, -98, -98, -4, 4], [300, 525, 98, 98, -4, 4]]
    names = ["总长", "首锥长度", "尾锥长度", "单侧翼展", "翼弦长", "翼厚", "拖曳环嵌入段长"]
    params = [dict(id=str(i), name=name) for i, name in enumerate(names)]
    result = apply_dimensions(params, [], None, FACES, ends)
    assert [o["params"][0]["measured_mm"] for o in result["objects"]] == [965, 80, 85, 98, 225, 8, None]
    assert result["objects"][-1]["status"] == "unmatched"
    from agents.a4_validation.agent import A4Agent
    issues = A4Agent._check_semantic_mapping({"parameters": params}, {"param_mapping": result})
    assert len(issues) == 1 and issues[0]["severity"] == "unverified"
    assert names[-1] in issues[0]["message"]
