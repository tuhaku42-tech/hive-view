import json, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import harvester as h

V2 = {"@id": "https://ex.org/m1/manifest.json", "@type": "sc:Manifest", "label": "Ms. Gr. 1",
      "metadata": [{"label": "Language", "value": "Greek"}, {"label": "Date", "value": [{"@value": "s. X"}]}],
      "sequences": [{"canvases": [
          {"label": "1r", "width": 100, "height": 200, "images": [{"resource": {"service": {"@id": "https://ex.org/iiif/img1"}}}]},
          {"label": "1v", "width": 100, "height": 200, "images": [{"resource": {"service": [{"@id": "https://ex.org/iiif/img2"}]}}]}]}]}
V3 = {"id": "https://ex.org/m2/manifest", "type": "Manifest", "label": {"en": ["Codex B"]},
      "metadata": [{"label": {"en": ["Language"]}, "value": {"none": ["Latin"]}}],
      "items": [{"type": "Canvas", "label": {"none": ["f.1"]}, "width": 10, "height": 20,
                 "items": [{"items": [{"body": {"service": [{"id": "https://ex.org/iiif3/a"}]}}]}]}]}
COLL = {"collections": [{"@id": "https://ex.org/c2"}], "manifests": [{"@id": V2["@id"]}],
        "items": [{"type": "Manifest", "id": V3["id"]}]}


def test_parse_v2():
    ms = h.parse_manifest(V2)
    assert ms.label == "Ms. Gr. 1" and ms.metadata["Language"] == "Greek" and ms.metadata["Date"] == "s. X"
    assert [p.image_service for p in ms.pages] == ["https://ex.org/iiif/img1", "https://ex.org/iiif/img2"]


def test_parse_v3():
    ms = h.parse_manifest(V3)
    assert ms.label == "Codex B" and ms.metadata["Language"] == "Latin"
    assert ms.pages[0].label == "f.1" and ms.pages[0].image_service == "https://ex.org/iiif3/a"


def test_collection_children():
    subs, mans = h.collection_children(COLL)
    assert subs == ["https://ex.org/c2"] and mans == [V2["@id"], V3["id"]]


class FakeHarvester(h.Harvester):
    def __init__(self, store, docs):
        super().__init__(store, delay=0)
        self.docs, self.calls = docs, 0
    def get_json(self, url):
        self.calls += 1
        return self.docs[url]


def test_harvest_dedupe_filter_and_export(tmp_path):
    store = h.Store(tmp_path / "db.sqlite")
    fh = FakeHarvester(store, {V2["@id"]: V2, V3["id"]: V3})
    s1 = fh.harvest([V2["@id"], V3["id"]], keyword="greek")
    assert s1["saved"] == 1 and s1["filtered_out"] == 1
    s2 = fh.harvest([V2["@id"]])
    assert s2["skipped_existing"] == 1  # resume: no refetch
    n = store.export(tmp_path / "o.csv", tmp_path / "o.json")
    assert n == 1 and json.loads((tmp_path / "o.json").read_text())[0]["page_count"] == 2
