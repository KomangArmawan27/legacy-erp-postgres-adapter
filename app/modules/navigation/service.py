import hashlib
import logging
import re
from typing import Any

from sqlalchemy.orm import Session

from app.modules.meta.service import MetaService
from app.modules.navigation.repository import NavigationRepository
from app.shared.roles import allowed
from app.shared.types import clean_caption

logger = logging.getLogger("erp-api")
repo = NavigationRepository()
meta_service = MetaService()

SUPPORTED_MENU_SCREEN_TYPES = {"browser"}

def compute_roles_hash(user_roles: list[str]) -> str:
    sorted_roles = sorted([r.strip().lower() for r in user_roles if r.strip()])
    raw = ",".join(sorted_roles).encode("utf-8")
    return hashlib.sha1(raw).hexdigest()[:8]

def natural_key(strid: str, object_id: int):
    def convert(text):
        return int(text) if text.isdigit() else text.lower()
    parts = [convert(c) for c in re.split(r'(\d+)', strid or "")]
    return (parts, object_id)

class NavigationService:
    def __init__(self):
        self.repo = repo
        self.meta_service = meta_service

    def get_menu_tree(self, db: Session, user_roles: list[str]) -> dict[str, Any]:
        rows = self.repo.get_control_objects(db)
        if not rows:
            return {"source": "control.objects", "count": 0, "items": []}

        # 1. Index rows by object_id
        nodes_by_id: dict[int, dict[str, Any]] = {}
        for r in rows:
            obj_id = r.get("object_id")
            if obj_id is not None:
                nodes_by_id[obj_id] = r

        # 2. Group children by object_parent & check orphans
        children_map: dict[int, list[dict[str, Any]]] = {}
        all_ids = set(nodes_by_id.keys())
        
        for r in rows:
            obj_id = r.get("object_id")
            parent_id = r.get("object_parent", 0)
            if parent_id != 0 and parent_id not in all_ids:
                logger.warning(f"Orphan navigation node dropped: id={obj_id} has missing parent_id={parent_id}")
                continue
            if parent_id not in children_map:
                children_map[parent_id] = []
            children_map[parent_id].append(r)

        # 3. Detect cycles and depth (max depth 6)
        valid_node_ids: set[int] = set()

        def check_node(node_id: int, current_depth: int, visited: set[int]) -> bool:
            if current_depth > 6:
                logger.warning(f"Navigation node depth > 6 dropped: id={node_id}")
                return False
            if node_id in visited:
                logger.warning(f"Cycle detected in navigation tree at id={node_id}")
                return False
            
            node = nodes_by_id.get(node_id)
            if not node:
                return False

            visited.add(node_id)
            node.get("object_parent", 0)
            
            # Check children
            child_list = children_map.get(node_id, [])
            # Sort siblings by object_strid, object_id
            child_list.sort(key=lambda x: natural_key(x.get("object_strid"), x.get("object_id")))
            
            valid_children = []
            for ch in child_list:
                ch_id = ch.get("object_id")
                if check_node(ch_id, current_depth + 1, visited.copy()):
                    valid_children.append(ch)
            
            children_map[node_id] = valid_children
            valid_node_ids.add(node_id)
            return True

        # Start from top-level nodes (parent 0)
        top_nodes = children_map.get(0, [])
        top_nodes.sort(key=lambda x: natural_key(x.get("object_strid"), x.get("object_id")))
        
        for top in top_nodes:
            check_node(top.get("object_id"), 1, set())

        # 4. Collect all command codes to resolve in batch
        all_commands = set()
        for r in rows:
            if r.get("object_id") in valid_node_ids:
                cmd = (r.get("object_command") or "").strip()
                if cmd:
                    all_commands.add(cmd)

        resolved_screens = self.meta_service.resolve_screens(db, all_commands)

        # 5. Build tree with visibility, cleaning, and resolution
        def build_tree_node(r: dict[str, Any], ancestor_visible: bool) -> dict[str, Any] | None:
            obj_id = r.get("object_id")
            if obj_id not in valid_node_ids:
                return None

            caption_raw = r.get("object_caption") or ""
            is_separator = (caption_raw.strip() == "-")

            command = (r.get("object_command") or "").strip()
            is_folder = not bool(command) and not is_separator

            # Own visibility check
            obj_visible_str = r.get("object_visible")
            own_visible = allowed(obj_visible_str, user_roles)

            # Screen-level visibility check if resolved screen exists (fail closed on empty hdr_level)
            screen_ref = resolved_screens.get(command) if command else None
            screen_visible = True
            if screen_ref:
                screen_visible = allowed(screen_ref.get("hdr_level"), user_roles)

            node_visible = ancestor_visible and own_visible and screen_visible

            # Clean fields
            caption = clean_caption(caption_raw)
            if not is_separator and not caption and command:
                parts = command.split(".")
                if len(parts) > 1:
                    caption = " ".join(parts[1:])
                else:
                    caption = command

            display_raw = (r.get("object_display") or "").strip()
            if display_raw.startswith("|"):
                display_raw = display_raw[1:].strip()
            title = clean_caption(display_raw) if display_raw else None

            icon_raw = (r.get("object_icon") or "").strip()
            icon_key = None
            if icon_raw:
                # filename without folders and extension, lower case
                filename = icon_raw.split("/")[-1].split("\\")[-1]
                name_part = filename.split(".")[0]
                if name_part:
                    icon_key = name_part.lower()

            shortcut_raw = r.get("object_shortcut")
            shortcut = None
            if shortcut_raw is not None:
                s_str = str(shortcut_raw).strip()
                if s_str and s_str.lower() != "null":
                    shortcut = s_str

            node_type = "separator" if is_separator else ("screen" if command else "folder")

            # Process children if folder
            children_result = []
            if is_folder or node_type == "folder":
                raw_children = children_map.get(obj_id, [])
                for ch in raw_children:
                    ch_node = build_tree_node(ch, ancestor_visible=node_visible)
                    if ch_node:
                        children_result.append(ch_node)

                # Prune separators: keep only between visible siblings (no leading, trailing, consecutive)
                pruned_children = []
                last_was_sep = True # treat start as having a separator to prevent leading separator
                for ch_node in children_result:
                    if ch_node["type"] == "separator":
                        if not last_was_sep:
                            pruned_children.append(ch_node)
                            last_was_sep = True
                    else:
                        pruned_children.append(ch_node)
                        last_was_sep = False
                
                # Remove trailing separator
                if pruned_children and pruned_children[-1]["type"] == "separator":
                    pruned_children.pop()

                children_result = pruned_children

                # Prune empty folder: folder with no visible descendant screens
                has_screen_descendant = any(
                    (c["type"] == "screen") or (c["type"] == "folder" and c.get("children"))
                    for c in children_result
                )
                if not has_screen_descendant:
                    return None

            if not node_visible:
                return None

            if is_separator:
                return {
                    "id": obj_id,
                    "type": "separator",
                    "caption": "-",
                    "title": None,
                    "iconKey": None,
                    "shortcut": None,
                }

            node: dict[str, Any] = {
                "id": obj_id,
                "type": node_type,
                "caption": caption,
                "title": title,
                "iconKey": icon_key,
                "shortcut": shortcut,
            }

            if is_folder or node_type == "folder":
                node["children"] = children_result

            if command:
                node["command"] = command
                if screen_ref:
                    node["hdrId"] = screen_ref.get("hdr_id")
                    stype = (screen_ref.get("hdr_type") or "").lower()
                    if stype == "detail":
                        stype = "form"
                    elif stype == "reportsti":
                        stype = "report"
                    node["screenType"] = stype
                    node["detailHdrId"] = screen_ref.get("detail_hdr_id") if stype == "browser" else None
                    
                    if stype in SUPPORTED_MENU_SCREEN_TYPES:
                        node["supported"] = True
                        node["reason"] = None
                    else:
                        node["supported"] = False
                        node["reason"] = "unsupported_type"
                else:
                    node["hdrId"] = None
                    node["screenType"] = None
                    node["detailHdrId"] = None
                    node["supported"] = False
                    node["reason"] = "unknown_screen"

            return node

        items = []
        for top in top_nodes:
            top_res = build_tree_node(top, ancestor_visible=True)
            if top_res:
                items.append(top_res)

        # Count total screen nodes in returned tree
        def count_screens(node_list: list[dict[str, Any]]) -> int:
            cnt = 0
            for n in node_list:
                if n.get("type") == "screen":
                    cnt += 1
                if n.get("children"):
                    cnt += count_screens(n["children"])
            return cnt

        screen_count = count_screens(items)

        return {
            "source": "control.objects",
            "count": screen_count,
            "items": items,
        }
