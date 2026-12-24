"""Per-map indexes shared by the navigation pipeline. No process-wide caches."""
from __future__ import annotations

from functools import cached_property
import json
from pathlib import Path

from .navigation import NavigationGeometry
from .obstacle_labels import ObstacleIndex


class WorldContext:
    """One manifest snapshot. Treat manifest and derived indexes as read-only.

    Load a new context when a world is replaced or for independent verification.
    The route search, ordinal prefixes, event selections and utterances always
    belong to an individual path. A context never caches them by route ID.
    """

    def __init__(self, manifest, map_dir=None, *, geometry=None, scene=None, obstacles=None):
        if not isinstance(manifest, dict):
            raise ValueError("manifest.json must contain a JSON object")
        self.manifest = manifest
        self.map_dir = Path(map_dir).resolve() if map_dir is not None else None
        if geometry is not None:
            self.geometry = geometry
        if scene is not None:
            self.scene = scene
        if obstacles is not None:
            self.obstacles = obstacles
        self._graphs = {}
        self._roads = {}
        self._views = {}

    @classmethod
    def load(cls, map_dir):
        root = Path(map_dir).expanduser().resolve()
        return cls(json.loads((root / "manifest.json").read_bytes()), root)

    @cached_property
    def geometry(self):
        return NavigationGeometry(self.manifest)

    @cached_property
    def scene(self):
        from instruction.events import build_scene_context
        return build_scene_context(self.manifest)

    @property
    def buildings(self):
        return self.scene.buildings

    @property
    def entrances(self):
        return self.scene.entrances

    @property
    def spatial(self):
        return self.scene.spatial

    @property
    def junctions(self):
        return self.scene.junctions

    @cached_property
    def obstacles(self):
        # In-memory, semantic-only instruction fixtures may have no voxel bounds.
        geometry = self.__dict__.get("geometry")
        if geometry is None and self.manifest.get("road_network", {}).get("obstacles") and (
                "bounds" in self.manifest.get("world", {})):
            geometry = self.geometry
        return ObstacleIndex(self.manifest, geometry)

    @cached_property
    def anchors(self):
        from route_generation.anchors import extract_and_validate_anchors
        return extract_and_validate_anchors(manifest=self.manifest, geometry=self.geometry,
                                            origin=self.geometry.origin, feet_y=self.geometry.origin[1])

    def graph(self, max_connector_distance=3):
        from route_generation.road_graph import build_road_graph
        if max_connector_distance not in self._graphs:
            self._graphs[max_connector_distance] = build_road_graph(
                manifest=self.manifest, anchors=self.anchors.anchors, geometry=self.geometry,
                origin=self.geometry.origin, feet_y=self.geometry.origin[1],
                max_connector_distance=max_connector_distance)
        return self._graphs[max_connector_distance]

    def check_route_config(self, config):
        if ((self.map_dir is not None and self.map_dir != config.manifest_path.parent.resolve())
                or config.world_id != config.manifest_path.parent.resolve().name
                or tuple(config.origin) != self.geometry.origin or config.feet_y != self.geometry.origin[1]):
            raise ValueError("Manifest world ID, origin or feet height mismatch")

    def road_index(self, config):
        from route_generation.long_route import _RoadIndex
        self.check_route_config(config)
        key = (config.max_connector_distance, config.bypass_side)
        if key not in self._roads:
            self._roads[key] = _RoadIndex(self.graph(key[0]), self.geometry, self.obstacles, config,
                                          self.scene, self.manifest.get("dynamic_obstacles", ()))
        return self._roads[key]

    def visibility(self, settings, *, cache_ratios=True):
        from instruction.visibility import VisibilityIndex
        if self.map_dir is None:
            raise ValueError("voxel visibility requires the map directory")
        # Includes FOV, resolution, pitch, range, sampling and exposure thresholds.
        key = (cache_ratios, tuple(sorted(settings.items())))
        if key not in self._views:
            self._views[key] = VisibilityIndex(self.manifest, self.map_dir / "voxels.npz",
                                                scene=self.scene, cache_ratios=cache_ratios, **settings)
        return self._views[key]

    def release_visibility(self):
        self._views.clear()

    @cached_property
    def environment(self):
        from difficulty.environment import environment_stats
        return environment_stats(self.manifest, scene=self.scene)
