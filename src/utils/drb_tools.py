"""
DaVinci Resolve .drb (bin export) inspection and element-level merge.

Pure Python — no Resolve connection needed. A .drb is a ZIP holding:
  project.xml
  MediaPool/Master/MpFolder.xml                       (root folder)
  MediaPool/Master/000_<Bin>/MpFolder.xml             (bin with the generators)

Text+ generators live as <Element><Sm2MpGenerator>...</Sm2MpGenerator></Element>
blocks inside the bin's <MediaVec>. Each generator's Fusion comp sits in a
double-zlib-compressed <CompositionBA> blob.

CRITICAL (from NXT-Captions research): NEVER recompress the nested comp blob —
Resolve then drops injected Notes/Tools. Merge by moving whole <Element> blocks
between .drb files with the comps left byte-for-byte untouched, only rewriting
each generator's <MpFolder> reference to the target bin's DbId.
"""

import re
import zipfile
from typing import Dict, Any, List, Optional


def _bin_mpfolder_path(names: List[str]) -> Optional[str]:
    """Pick the top-level bin MpFolder.xml (skip nested/'old' folders)."""
    cands = [n for n in names
             if n.endswith("MpFolder.xml") and "000_" in n and "000_old" not in n]
    # shortest path depth = top-level bin
    return min(cands, key=lambda p: p.count("/")) if cands else None


def inspect(path: str) -> Dict[str, Any]:
    """List the folders and Text+ generators inside a .drb."""
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        entries = []
        for n in names:
            if n.endswith("MpFolder.xml"):
                x = z.read(n).decode("utf-8", "ignore")
                folder_dbid = None
                fm = re.search(r"<Sm2MpFolder[^>]*DbId=\"([^\"]+)\"", x)
                if fm:
                    folder_dbid = fm.group(1)
                gens = []
                for gm in re.finditer(r"<Sm2MpGenerator\b.*?</Sm2MpGenerator>", x, re.S):
                    block = gm.group(0)
                    nm = re.search(r"<Name>([^<]*)</Name>", block)
                    dbid = re.search(r"DbId=\"([^\"]+)\"", block)
                    mpf = re.search(r"<MpFolder>([^<]*)</MpFolder>", block)
                    gens.append({
                        "name": nm.group(1) if nm else None,
                        "dbid": dbid.group(1) if dbid else None,
                        "parent_folder_dbid": mpf.group(1) if mpf else None,
                        "size_bytes": len(block),
                    })
                entries.append({"file": n, "folder_dbid": folder_dbid,
                                "generator_count": len(gens), "generators": gens})
        return {"success": True, "path": path, "files": names, "folders": entries}


def _extract_elements(xml: str) -> List[str]:
    """Return full <Element>...</Element> blocks that contain a Sm2MpGenerator."""
    out = []
    for em in re.finditer(r"<Element>.*?</Element>", xml, re.S):
        if "<Sm2MpGenerator" in em.group(0):
            out.append(em.group(0))
    return out


def merge(source_path: str, target_path: str, out_path: str,
          generator_names: Optional[List[str]] = None) -> Dict[str, Any]:
    """Copy generator <Element> blocks from source .drb into target .drb's bin.

    Comps are moved verbatim (never recompressed). Each moved generator's
    <MpFolder> is rewritten to the target bin folder's DbId so it lands in the
    right bin. Writes a new .drb to out_path.
    """
    with zipfile.ZipFile(source_path) as zs:
        s_names = zs.namelist()
        s_bin = _bin_mpfolder_path(s_names)
        if not s_bin:
            return {"error": f"No bin MpFolder.xml found in source {source_path}"}
        s_xml = zs.read(s_bin).decode("utf-8", "ignore")

    with zipfile.ZipFile(target_path) as zt:
        t_names = zt.namelist()
        t_bin = _bin_mpfolder_path(t_names)
        if not t_bin:
            return {"error": f"No bin MpFolder.xml found in target {target_path}"}
        t_files = {n: zt.read(n) for n in t_names}
        t_xml = t_files[t_bin].decode("utf-8", "ignore")

    t_dbid_m = re.search(r"<Sm2MpFolder[^>]*DbId=\"([^\"]+)\"", t_xml)
    if not t_dbid_m:
        return {"error": "Could not read target bin folder DbId"}
    target_dbid = t_dbid_m.group(1)

    elements = _extract_elements(s_xml)
    moved = []
    to_insert = []
    for el in elements:
        nm = re.search(r"<Name>([^<]*)</Name>", el)
        gname = nm.group(1) if nm else None
        if generator_names and gname not in generator_names:
            continue
        # rewrite the generator's parent folder ref to the target bin (lambda: keep \n literal)
        el2 = re.sub(r"<MpFolder>[^<]*</MpFolder>",
                     lambda m: f"<MpFolder>{target_dbid}</MpFolder>", el, count=1)
        to_insert.append(el2)
        moved.append(gname)

    if not to_insert:
        return {"error": f"No matching generators found in source (asked: {generator_names})."}

    # insert the element blocks into the target bin's <MediaVec>
    insertion = "".join(to_insert)
    if "</MediaVec>" not in t_xml:
        return {"error": "Target bin has no <MediaVec> to insert into."}
    new_t_xml = re.sub(r"</MediaVec>", lambda m: insertion + "</MediaVec>", t_xml, count=1)
    t_files[t_bin] = new_t_xml.encode("utf-8")

    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as zo:
        for n, data in t_files.items():
            zo.writestr(n, data)

    return {"success": True, "out_path": out_path, "merged_generators": moved,
            "target_bin_dbid": target_dbid, "target_bin_file": t_bin}
