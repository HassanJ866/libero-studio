"""Named, reviewable cohorts of immutable Mosaico clip references.

Groups are studio metadata, not a second copy of recordings. Existing v1 saved
clips remain readable; the first extended write preserves a pre-groups backup.
Caller holds the server's collection lock during read-modify-write operations.
"""
import json
from pathlib import Path
import shutil
import time
from uuid import uuid4


class GroupStore:
    def __init__(self, path):
        self.path = Path(path)

    def read(self):
        data = json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else dict(version=1, items=[])
        data.setdefault("groups", [])
        assigned = {identity for group in data["groups"] if group["id"] != "legacy" for identity in group["clip_ids"]}
        legacy = next((group for group in data["groups"] if group["id"] == "legacy"), None)
        prior = set((legacy or {}).get("clip_ids", []))
        remaining = [item["id"] for item in data["items"] if item["id"] in prior or item["id"] not in assigned]
        data["groups"] = [group for group in data["groups"] if group["id"] != "legacy"]
        if remaining:
            group = legacy or dict(id="legacy", title="Previously saved moments", description="",
                                   reviews={}, created_at=0, query=None)
            group["clip_ids"] = remaining
            data["groups"].append(group)
        return data

    def write(self, data):
        if self.path.exists():
            previous = json.loads(self.path.read_text(encoding="utf-8"))
            backup = self.path.with_name("collections-v1.pre-groups.json")
            if "groups" not in previous and not backup.exists():
                shutil.copyfile(self.path, backup)
        pending = self.path.with_suffix(".tmp")
        pending.write_text(json.dumps(data, indent=2), encoding="utf-8")
        pending.replace(self.path)

    @staticmethod
    def get(data, identity):
        group = next((group for group in data["groups"] if group["id"] == identity), None)
        if group is None:
            raise ValueError("Moment group not found")
        return group

    @staticmethod
    def members(data, group, included_only=False):
        indexed = {item["id"]: item for item in data["items"]}
        return [dict(indexed[key], **group.get("origins", {}).get(key, {})) for key in group["clip_ids"]
                if key in indexed and (not included_only or group.get("reviews", {}).get(key) != "exclude")]

    def create(self, data, title, description, items, query, creation_key=None, initial_review=None):
        if creation_key is not None:
            if not isinstance(creation_key, str) or not 1 <= len(creation_key) <= 100:
                raise ValueError("Invalid group creation key")
            existing = next((g for g in data["groups"] if g.get("creation_key") == creation_key), None)
            if existing:
                return existing
        if initial_review not in (None, "keep"):
            raise ValueError("Invalid initial review")
        title = str(title).strip()
        if not 1 <= len(title) <= 100:
            raise ValueError("Give the group a name of one to 100 characters")
        if sum(not group.get("archived") for group in data["groups"]) >= 50:
            raise ValueError("At most 50 groups can be stored")
        group = dict(id=uuid4().hex[:24], title=title, description=str(description)[:600],
                     clip_ids=[], query=query, reviews={}, created_at=time.time(),
                     membership="explicitly selected source windows; exclusions are reversible")
        if creation_key:
            group["creation_key"] = creation_key
        if initial_review:
            group["reviews"] = {item["id"]: initial_review for item in items}
        data["groups"].append(group)
        return self.add(data, group["id"], items)

    def add(self, data, identity, items):
        group = self.get(data, identity)
        if group.get("archived"):
            raise ValueError("This group is archived")
        indexed = {item["id"]: item for item in data["items"]}
        member_ids = list(group["clip_ids"])
        origins = dict(group.get("origins", {}))
        for item in items:
            key = item["id"]
            indexed.setdefault(key, dict(item, saved_at=time.time()))
            if key not in member_ids:
                member_ids.append(key)
                origins[key] = {field: item[field] for field in
                                ("query", "source_query", "match_start_ns", "match_end_ns", "match_topics", "context_s") if field in item}
        if len(member_ids) > 100 or len(indexed) > 500:
            raise ValueError("A group holds up to 100 clips and the library holds up to 500 distinct clips")
        group.update(clip_ids=member_ids, origins=origins)
        data["items"] = list(indexed.values())
        self.write(data)
        return group

    def review(self, data, identity, clip_id, decision):
        group = self.get(data, identity)
        if clip_id not in group["clip_ids"] or decision not in ("keep", "exclude", "reset"):
            raise ValueError("Invalid group member or review decision")
        if decision == "reset":
            group.setdefault("reviews", {}).pop(clip_id, None)
        else:
            group.setdefault("reviews", {})[clip_id] = decision
        self.write(data)
        return group
