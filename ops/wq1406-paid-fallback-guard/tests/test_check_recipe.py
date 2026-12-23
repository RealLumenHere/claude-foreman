import copy, pathlib, unittest
import yaml
import sys
sys.path.insert(0, str(pathlib.Path(__file__).parent.parent))
from check_recipe import check
R = yaml.safe_load((pathlib.Path(__file__).parent.parent / "auto-dispatch.recipe.yaml").read_text())
R["slots"] = {"local": ["loc"], "free": ["fre"]}
def m(n, base=None, cost=None):
    p = {"model": "x/" + n, "api_base": base}
    if cost is not None: p.update(input_cost_per_token=cost, output_cost_per_token=cost)
    return {"model_name": n, "litellm_params": p}
C = {"model_list": [m("loc", "http://100.122.44.81:11434"), m("loc2", "http://172.17.0.1:1"), m("fre", None, 0.0), m("pay")]}
def run(rs=None, ls=None, recipe=R):
    return check(recipe, {**C, "router_settings": rs or {}, "litellm_settings": ls or {}})
class T(unittest.TestCase):
    def test_clean(self): self.assertEqual(run({"fallbacks": [{"loc": ["loc2"]}, {"pay": ["fre", "loc"]}]}), [])
    def test_each_kind_and_source(self):
        for k in ("fallbacks", "context_window_fallbacks", "content_policy_fallbacks"):
            for s in ("loc", "fre"):
                self.assertEqual(len(run({k: [{s: ["pay"]}]})), 1); self.assertEqual(len(run(None, {k: [{s: ["pay"]}]})), 1)
    def test_alias(self): self.assertEqual(len(run({"model_group_alias": {"a": "loc", "b": "pay"}, "fallbacks": [{"a": ["b"]}]})), 1)
    def test_default(self): self.assertTrue(run({"default_fallbacks": ["pay"]}))
    def test_unknown_target_is_paid(self): self.assertEqual(len(run({"fallbacks": [{"loc": ["ghost"]}]})), 1)
    def test_local_to_free_blocked(self): self.assertEqual(len(run({"fallbacks": [{"loc": ["fre"]}]})), 1)
    def test_recipe_edits(self):
        a = copy.deepcopy(R); a["ladders"]["cloud"].insert(0, "free"); self.assertTrue(run(recipe=a))
        b = copy.deepcopy(R); b["cost_classes"]["local"]["may_fall_to"].append("paid"); self.assertTrue(run(recipe=b))
        c = copy.deepcopy(R); c["slots"]["free"] = ["pay"]; self.assertTrue(run(recipe=c))
if __name__ == "__main__":
    unittest.main()
