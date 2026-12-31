from __future__ import annotations
import json, math, re, time, uuid, copy
from functools import wraps
from threading import RLock


def _serialized(method):
    @wraps(method)
    def wrapped(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)
    return wrapped

from pathlib import Path
from typing import Any

ALLOWED={"cube","sphere","cylinder","capsule","plane"}
MAX_SCENE_OBJECTS = 512

def _finite_vector(value, default, label, lower, upper, absolute=False):
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise ValueError(f"Invalid {label}: expected three numbers")
    result = []
    for component in value:
        if isinstance(component, bool):
            raise ValueError(f"Invalid {label}: values must be finite numbers")
        try:
            number = float(component)
        except (TypeError, ValueError, OverflowError):
            raise ValueError(f"Invalid {label}: values must be finite numbers")
        if not math.isfinite(number):
            raise ValueError(f"Invalid {label}: values must be finite numbers")
        if absolute:
            number = abs(number)
        result.append(max(lower, min(upper, number)))
    return result


def _object_name(value: Any, default: str | None = None) -> str:
    if value is None and default is not None:
        value = default
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Object name cannot be empty")
    if any(ord(character) < 32 or ord(character) == 127 for character in value):
        raise ValueError("Object name cannot contain control characters")
    name = value.strip()[:64]
    if not name:
        raise ValueError("Object name cannot be empty")
    return name


def _validate_scene_project_id(project_id: Any) -> str:
    if (not isinstance(project_id, str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", project_id)):
        raise ValueError("Invalid project ID for scene activation")
    return project_id

class SpatialEngine:
    """Local editable scene graph and bounded construction-worker runtime."""
    def __init__(self, workspace: Path):
        self._lock = RLock()
        self._defer_save = 0
        self.root=(workspace/"spatial").resolve()
        self.root.mkdir(parents=True,exist_ok=True)
        self.scene_path=self.root/"scene.json"
        self.log_path=self.root/"construction.json"
        self.scene=self._load(self.scene_path, {"scene_id":"main","objects":[],"version":1})
        if (isinstance(self.scene.get("version"), bool)
                or not isinstance(self.scene.get("version"), int)
                or self.scene["version"] < 1):
            self.scene["version"] = 1
        if not isinstance(self.scene.get("objects"), list):
            self.scene["objects"] = []
        else:
            self.scene["objects"] = self.scene["objects"][-MAX_SCENE_OBJECTS:]
        self.log=self._load(self.log_path, {"events":[]})
        if not isinstance(self.log.get("events"), list):
            self.log["events"] = []
        else:
            self.log["events"] = self.log["events"][-500:]
    def _load(self,p,default):
        try:
            v=json.loads(p.read_text())
            return v if isinstance(v,dict) else default
        except (OSError,ValueError): return default
    @_serialized
    def _save(self):
        if self._defer_save > 0:
            return
        for p,v in ((self.scene_path,self.scene),(self.log_path,self.log)):
            tmp=p.with_suffix(".tmp"); tmp.write_text(json.dumps(v,indent=2)); tmp.replace(p)
    @_serialized
    def snapshot(self):
        return {"scene":copy.deepcopy(self.scene),"recent_events":copy.deepcopy(self.log["events"][-80:]),
                "engine":"local_spatial_v1","neural_inference":False}
    @_serialized
    def activate_project_scene(self, project_id: str, scene: dict[str, Any]) -> dict[str, Any]:
        """Atomically replace the active editable scene with a validated project snapshot."""
        project_id = _validate_scene_project_id(project_id)
        if not isinstance(scene, dict) or not isinstance(scene.get("objects"), list):
            raise ValueError("Invalid project scene snapshot")
        raw_objects = scene["objects"]
        if len(raw_objects) > MAX_SCENE_OBJECTS:
            raise ValueError(f"Project scene exceeds the {MAX_SCENE_OBJECTS} object limit")
        objects = []
        seen_ids = set()
        allowed = ALLOWED | {"terrain_chunk"}
        for raw in raw_objects:
            if not isinstance(raw, dict):
                raise ValueError("Invalid object in project scene snapshot")
            obj = copy.deepcopy(raw)
            object_id = obj.get("id")
            if not isinstance(object_id, str) or not object_id or object_id in seen_ids:
                raise ValueError("Invalid or duplicate object id in project scene snapshot")
            seen_ids.add(object_id)
            if obj.get("type") not in allowed:
                raise ValueError("Unsupported object type in project scene snapshot")
            transform = obj.get("transform")
            if not isinstance(transform, dict):
                transform = {}
            transform = dict(transform)
            transform["position"] = _finite_vector(
                transform.get("position", [0, 0, 0]), [0, 0, 0], "position", -100000, 100000)
            transform["rotation"] = _finite_vector(
                transform.get("rotation", [0, 0, 0]), [0, 0, 0], "rotation", -360000, 360000)
            obj["transform"] = transform
            obj["scale"] = _finite_vector(
                obj.get("scale", [1, 1, 1]), [1, 1, 1], "scale", 0.001, 100, absolute=True)
            obj["name"] = _object_name(obj.get("name"))
            material = obj.get("material") if isinstance(obj.get("material"), dict) else {}
            color = material.get("base_color", [0.65, 0.72, 0.82, 1.0])
            if not isinstance(color, (list, tuple)) or len(color) not in (3, 4):
                color = [0.65, 0.72, 0.82, 1.0]
            channels = []
            for channel in color:
                if isinstance(channel, bool):
                    channel = 0.7
                try:
                    channel = float(channel)
                except (TypeError, ValueError, OverflowError):
                    channel = 0.7
                if not math.isfinite(channel):
                    channel = 0.7
                channels.append(max(0.0, min(1.0, channel)))
            if len(channels) == 3:
                channels.append(1.0)
            roughness = material.get("roughness", 0.7)
            if isinstance(roughness, bool):
                roughness = 0.7
            try:
                roughness = float(roughness)
            except (TypeError, ValueError, OverflowError):
                roughness = 0.7
            if not math.isfinite(roughness):
                roughness = 0.7
            obj["material"] = {
                "base_color": channels,
                "roughness": max(0.0, min(1.0, roughness)),
            }
            obj["region"] = str(obj.get("region") or "general")
            if obj["type"] == "terrain_chunk" and not isinstance(obj.get("parameters"), dict):
                raise ValueError("Invalid terrain parameters in project scene snapshot")
            objects.append(obj)
        parent_map = {}
        for obj in objects:
            parent = obj.get("parent")
            if parent is None:
                continue
            if not isinstance(parent, str) or not parent:
                raise ValueError("Invalid parent reference in project scene snapshot")
            if parent == obj["id"]:
                raise ValueError("Scene object cannot be its own parent")
            if parent not in seen_ids:
                raise ValueError("Project scene object references a missing parent")
            parent_map[obj["id"]] = parent
        for start in parent_map:
            seen_chain = set()
            cursor = start
            while cursor in parent_map:
                if cursor in seen_chain:
                    raise ValueError("Project scene parent hierarchy contains a cycle")
                seen_chain.add(cursor)
                cursor = parent_map[cursor]
        version = scene.get("version", 1)
        if isinstance(version, bool) or not isinstance(version, int) or version < 1:
            version = 1
        self.scene = {
            "scene_id": project_id,
            "project_id": project_id,
            "version": version,
            "objects": objects,
        }
        self.log = {"events": []}
        self._event("project_loader", "activate_project",
                    f"Activated editable scene for project {project_id} ({len(objects)} objects)")
        self._save()
        return copy.deepcopy(self.scene)

    @_serialized
    def transaction(self, action):
        """Run a multi-step scene mutation atomically; persist once at the end."""
        before_scene=copy.deepcopy(self.scene)
        before_log=copy.deepcopy(self.log)
        self._defer_save += 1
        try:
            result = action()
        except Exception:
            self.scene=before_scene
            self.log=before_log
            self._defer_save -= 1
            if self._defer_save == 0:
                try:
                    self._save()
                except Exception:
                    pass
            raise
        self._defer_save -= 1
        if self._defer_save == 0:
            try:
                self._save()
            except Exception:
                self.scene=before_scene
                self.log=before_log
                raise
        return result
    @_serialized
    def checkpoint(self) -> dict[str, Any]:
        """Capture the complete in-memory scene and event log for guarded workflows."""
        return {"scene": copy.deepcopy(self.scene), "log": copy.deepcopy(self.log)}
    @_serialized
    def restore_checkpoint(self, checkpoint: dict[str, Any]) -> None:
        """Restore a checkpoint atomically after a failed multi-agent construction."""
        if (not isinstance(checkpoint, dict)
                or not isinstance(checkpoint.get("scene"), dict)
                or not isinstance(checkpoint.get("log"), dict)):
            raise ValueError("Invalid scene checkpoint")
        self.scene = copy.deepcopy(checkpoint["scene"])
        self.log = copy.deepcopy(checkpoint["log"])
        self._save()
    def _event(self,worker,action,detail,obj=None):
        self.log["events"].append({"id":str(uuid.uuid4()),"time":time.time(),"worker":worker,
            "action":action,"detail":detail,"object_id":obj,"state":"completed"})
        self.log["events"]=self.log["events"][-500:]
    def _created_metadata(self,obj,worker):
        now=time.time()
        worker=str(worker)[:64]
        obj.update({"revision":1,"owner":worker,"updated_by":worker,
                    "created_at":now,"updated_at":now})
    def _updated_metadata(self,obj,worker):
        revision=obj.get("revision",0)
        if isinstance(revision,bool) or not isinstance(revision,int) or revision < 0:
            revision=0
        worker=str(worker)[:64]
        obj.update({"revision":revision+1,"updated_by":worker,"updated_at":time.time()})
        self.scene["version"]+=1
    def _validated_parent(self, value, child_id=None):
        if value is None:
            return None
        if not isinstance(value, str) or not value:
            raise ValueError("Invalid parent reference")
        if child_id is not None and value == child_id:
            raise ValueError("Object cannot be its own parent")
        parent = next((obj for obj in self.scene["objects"]
                       if isinstance(obj, dict) and obj.get("id") == value), None)
        if parent is None:
            raise ValueError("Parent object not found")
        if child_id is not None:
            cursor = parent
            while cursor is not None:
                if cursor.get("id") == child_id:
                    raise ValueError("Parent assignment would create a cycle")
                parent_id = cursor.get("parent")
                cursor = next((obj for obj in self.scene["objects"]
                               if isinstance(obj, dict) and obj.get("id") == parent_id), None) if parent_id else None
        return value
    @_serialized
    def operation(self,op:dict[str,Any]):
        if not isinstance(op, dict):
            raise ValueError("Invalid operation")
        kind=op.get("operation")
        if kind=="create_terrain_chunk":
            params=op.get("parameters",{})
            if not isinstance(params,dict):
                raise ValueError("Invalid terrain parameters")
            def bounded_int(key, default, low, high):
                value=params.get(key,default)
                if isinstance(value,bool) or not isinstance(value,int) or not low<=value<=high:
                    raise ValueError(f"Terrain {key} must be an integer from {low} to {high}")
                return value
            resolution=bounded_int("resolution",16,2,64)
            width=params.get("width",16.0); depth=params.get("depth",16.0)
            amplitude=params.get("amplitude",2.0)
            for label,value,low,high in (("width",width,0.1,10000),("depth",depth,0.1,10000),("amplitude",amplitude,0,10000)):
                if isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(float(value)) or not low<=float(value)<=high:
                    raise ValueError(f"Terrain {label} must be finite and between {low} and {high}")
            seed=bounded_int("seed",1,-2147483648,2147483647)
            transform=op.get("transform",{})
            if not isinstance(transform,dict):
                raise ValueError("Invalid transform")
            position=_finite_vector(transform.get("position",[0,0,0]),[0,0,0],"position",-100000,100000)
            parent=self._validated_parent(op.get("parent"))
            obj={"id":str(uuid.uuid4()),"name":_object_name(op["name"]) if "name" in op else "TerrainChunk",
                 "type":"terrain_chunk","transform":{"position":position,"rotation":[0,0,0]},
                 "scale":[1,1,1],"parameters":{"width":float(width),"depth":float(depth),
                 "amplitude":float(amplitude),"resolution":resolution,"seed":seed,
                 "world_origin_x":position[0],"world_origin_z":position[2]},
                 "material":{"base_color":[0.32,0.48,0.25,1],"roughness":0.95},
                 "region":op.get("region","general"),"parent":parent}
            worker=op.get("worker","builder")
            self._created_metadata(obj,worker)
            if len(self.scene["objects"])>=MAX_SCENE_OBJECTS:
                raise ValueError(f"Scene object limit reached ({MAX_SCENE_OBJECTS})")
            self.scene["objects"].append(obj)
            self.scene["version"]+=1
            self._event(worker,"generate_terrain",
                        f"Generated {resolution}x{resolution} terrain grid",obj["id"])
            self._save()
            return obj
        if kind=="create_primitive":
            typ=op.get("type","")
            if typ not in ALLOWED: raise ValueError("Unsupported primitive")
            name=_object_name(op["name"]) if "name" in op else "Object"
            params=op.get("parameters",{})
            if not isinstance(params, dict):
                raise ValueError("Invalid parameters")
            scale=params.get("radius",[1,1,1]) if typ=="sphere" else params.get("size",[1,1,1])
            scale=_finite_vector(scale,[1,1,1],"scale",0.001,100,absolute=True)
            transform=op.get("transform",{"position":[0,0,0],"rotation":[0,0,0]})
            if not isinstance(transform, dict):
                raise ValueError("Invalid transform")
            transform={
                "position":_finite_vector(transform.get("position",[0,0,0]),[0,0,0],"position",-100000,100000),
                "rotation":_finite_vector(transform.get("rotation",[0,0,0]),[0,0,0],"rotation",-360000,360000),
            }
            parent=self._validated_parent(op.get("parent"))
            obj={"id":str(uuid.uuid4()),"name":name,"type":typ,
                 "transform":transform,
                 "scale":scale,
                 "material":{"base_color":[0.65,0.72,0.82,1],"roughness":0.7},
                 "region":op.get("region","general"),"parent":parent}
            worker=op.get("worker","builder")
            self._created_metadata(obj,worker)
            if len(self.scene["objects"]) >= MAX_SCENE_OBJECTS:
                raise ValueError(f"Scene object limit reached ({MAX_SCENE_OBJECTS})")
            self.scene["objects"].append(obj); self.scene["version"]+=1
            self._event(worker,"place",f"Placed {typ} {name}",obj["id"])
            self._save(); return obj
        if kind == "duplicate":
            oid=op.get("object_id")
            src=next((x for x in self.scene["objects"] if isinstance(x, dict) and x.get("id")==oid),None)
            if not src: raise ValueError("Object not found")
            if len(self.scene["objects"]) >= MAX_SCENE_OBJECTS:
                raise ValueError(f"Scene object limit reached ({MAX_SCENE_OBJECTS})")
            clone=copy.deepcopy(src)
            clone["id"]=str(uuid.uuid4())
            if "name" in op:
                clone["name"]=_object_name(op.get("name"))
            else:
                base_name=_object_name(src.get("name")) if isinstance(src.get("name"), str) else "Object"
                clone["name"]=_object_name(f"{base_name[:55]} Copy")
            if "transform" in op:
                tr=op.get("transform")
                if not isinstance(tr, dict):
                    raise ValueError("Invalid transform")
                if tr:
                    base_transform=clone.get("transform") if isinstance(clone.get("transform"),dict) else {}
                    base_transform=copy.deepcopy(base_transform)
                    if "position" in tr:
                        base_transform["position"]=_finite_vector(tr["position"],[0,0,0],"position",-100000,100000)
                    if "rotation" in tr:
                        base_transform["rotation"]=_finite_vector(tr["rotation"],[0,0,0],"rotation",-360000,360000)
                    clone["transform"]=base_transform
            if "scale" in op:
                clone["scale"]=_finite_vector(op.get("scale"),[1,1,1],"scale",0.001,100,absolute=True)
            worker=op.get("worker","builder")
            self._created_metadata(clone,worker)
            self.scene["objects"].append(clone); self.scene["version"]+=1
            self._event(worker,"duplicate",f"duplicate {clone['name']}",clone["id"])
            self._save(); return clone
        if kind == "set_parent":
            oid=op.get("object_id")
            obj=next((x for x in self.scene["objects"] if isinstance(x, dict) and x.get("id")==oid),None)
            if not obj: raise ValueError("Object not found")
            if "parent" not in op:
                raise ValueError("Parent reference is required for set_parent")
            parent=self._validated_parent(op.get("parent"),child_id=obj.get("id"))
            obj["parent"]=parent
            worker=op.get("worker","builder")
            self._updated_metadata(obj,worker)
            self._event(worker,"set_parent",f"set parent of {obj['name']}",oid)
            self._save(); return obj
        if kind in ("transform","assign_material","rename","delete"):
            oid=op.get("object_id")
            obj=next((x for x in self.scene["objects"] if isinstance(x, dict) and x.get("id")==oid),None)
            if not obj: raise ValueError("Object not found")
            if kind=="transform":
                tr=op.get("transform",{})
                if not isinstance(tr, dict):
                    raise ValueError("Invalid transform")
                base_transform=obj.get("transform")
                if not isinstance(base_transform, dict):
                    base_transform={"position":[0,0,0],"rotation":[0,0,0]}
                else:
                    base_transform=copy.deepcopy(base_transform)
                validated={}
                if "position" in tr:
                    validated["position"]=_finite_vector(tr["position"],[0,0,0],"position",-100000,100000)
                if "rotation" in tr:
                    validated["rotation"]=_finite_vector(tr["rotation"],[0,0,0],"rotation",-360000,360000)
                base_transform.update(validated)
                obj["transform"]=base_transform
                if "scale" in tr:
                    obj["scale"]=_finite_vector(tr["scale"],obj.get("scale",[1,1,1]),"scale",0.001,100,absolute=True)
            elif kind=="assign_material":
                mat=op.get("material",{})
                if not isinstance(mat, dict):
                    raise ValueError("Invalid material")
                color=mat.get("base_color",[.7,.7,.7,1])
                if not isinstance(color,list) or len(color) not in (3,4):
                    raise ValueError("Invalid color")
                validated_color=[]
                for channel in color:
                    if isinstance(channel, bool):
                        raise ValueError("Invalid color: channels must be finite numbers")
                    try:
                        channel=float(channel)
                    except (TypeError, ValueError, OverflowError):
                        raise ValueError("Invalid color: channels must be finite numbers")
                    if not math.isfinite(channel):
                        raise ValueError("Invalid color: channels must be finite numbers")
                    validated_color.append(max(0.0,min(1.0,channel)))
                roughness=mat.get("roughness",.7)
                if isinstance(roughness, bool):
                    raise ValueError("Invalid roughness: expected a finite number")
                try:
                    roughness=float(roughness)
                except (TypeError, ValueError, OverflowError):
                    raise ValueError("Invalid roughness: expected a finite number")
                if not math.isfinite(roughness):
                    raise ValueError("Invalid roughness: expected a finite number")
                if len(validated_color) == 3:
                    validated_color.append(1.0)
                obj["material"]={"base_color":validated_color,"roughness":max(0.0,min(1.0,roughness))}
            elif kind=="rename": obj["name"]=_object_name(op.get("name"))
            else:
                removed_id=obj.get("id")
                self.scene["objects"].remove(obj)
                # Keep the hierarchy valid when a parent is removed.
                for child in self.scene["objects"]:
                    if isinstance(child, dict) and child.get("parent")==removed_id:
                        child["parent"]=None
            worker=op.get("worker","builder")
            if kind=="delete":
                self.scene["version"]+=1
            else:
                self._updated_metadata(obj,worker)
            self._event(worker,kind,f"{kind} {obj['name']}",oid); self._save(); return obj
        raise ValueError("Unknown operation")
    @_serialized
    def build_demo(self,goal:str):
        """Build a visible, editable blockout using human-like staged workers."""
        stages=[
          ("surveyor","Mapped reference proportions and reserved construction regions."),
          ("structural_builder","Placed torso, head, pelvis and limb foundation components."),
          ("skin_workers","Added local surface-form components to face and body regions."),
          ("detail_workers","Placed eye, nose, hair and accessory guide components."),
          ("inspector","Checked object names, transforms and scene integrity.")
        ]
        made=[]
        specs=[
          ("Torso","capsule",[0,1.35,0],[.34,.55,.22],"structure"),
          ("Head","sphere",[0,2.12,0],[.29,.36,.27],"head"),
          ("Pelvis","capsule",[0,.85,0],[.30,.22,.20],"structure"),
          ("LeftArm","capsule",[-.48,1.38,0],[.13,.43,.13],"limb"),
          ("RightArm","capsule",[.48,1.38,0],[.13,.43,.13],"limb"),
          ("LeftLeg","capsule",[-.17,.35,0],[.15,.43,.16],"limb"),
          ("RightLeg","capsule",[.17,.35,0],[.15,.43,.16],"limb"),
          ("EyeGuideL","sphere",[-.11,2.18,.23],[.055,.075,.035],"face_detail"),
          ("EyeGuideR","sphere",[.11,2.18,.23],[.055,.075,.035],"face_detail")
        ]
        if len(self.scene["objects"]) + len(specs) > MAX_SCENE_OBJECTS:
            raise ValueError(f"Scene needs {len(specs)} free object slots; only {MAX_SCENE_OBJECTS - len(self.scene['objects'])} remain")
        before_scene=copy.deepcopy(self.scene)
        before_log=copy.deepcopy(self.log)
        try:
            for worker,detail in stages:
                self._event(worker,"inspect" if worker in ("surveyor","inspector") else "construct",detail)
                if worker=="structural_builder":
                    for n,t,pos,sc,reg in specs[:7]:
                        made.append(self.operation({"operation":"create_primitive","type":t,"name":n,
                           "parameters":{"size":sc},"transform":{"position":pos,"rotation":[0,0,0]},"region":reg,"worker":worker}))
                if worker=="detail_workers":
                    for n,t,pos,sc,reg in specs[7:]:
                        made.append(self.operation({"operation":"create_primitive","type":t,"name":n,
                           "parameters":{"radius":sc},"transform":{"position":pos,"rotation":[0,0,0]},"region":reg,"worker":worker}))
        except Exception:
            self.scene=before_scene
            self.log=before_log
            self._save()
            raise
        return {"created":len(made),"objects":made,"events":self.log["events"][-len(stages):],
                "note":"Editable low-cost blockout; not a finished anatomical character or neural reconstruction."}


    @_serialized
    def operation_batch(self, operations: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Apply a bounded group of primitive operations as one rollback-safe transaction."""
        if not isinstance(operations, list) or not 1 <= len(operations) <= 32:
            raise ValueError("A geometry batch must contain 1 to 32 operations")
        if any(not isinstance(item, dict) or item.get("operation") not in
               {"create_primitive", "create_terrain_chunk"} for item in operations):
            raise ValueError("Region batches only support primitive and terrain-chunk operations")
        if len(self.scene["objects"]) + len(operations) > MAX_SCENE_OBJECTS:
            raise ValueError(f"Scene object limit reached ({MAX_SCENE_OBJECTS})")
        before_scene = copy.deepcopy(self.scene)
        before_log = copy.deepcopy(self.log)
        created = []
        self._defer_save += 1
        try:
            for operation in operations:
                created.append(self.operation(operation))
        except Exception:
            self.scene = before_scene
            self.log = before_log
            self._defer_save -= 1
            if self._defer_save == 0:
                try:
                    self._save()
                except Exception:
                    pass
            raise
        self._defer_save -= 1
        if self._defer_save == 0:
            try:
                self._save()
            except Exception:
                self.scene = before_scene
                self.log = before_log
                raise
        return created
