"""xmp_meta.py — 照片 XMP sidecar 的元数据读写（0.10.0 DAM）

只处理与目录相关的标准字段：
  xmp:Rating   0..5；-1 = 排除（Lightroom 约定）
  xmp:Label    Red / Yellow / Green / Blue / Purple
  dc:subject   关键词（rdf:Bag/rdf:li）

与 photo_scorer.handle_export_xmp 的旧实现不同：这里**合并**写回，保留 sidecar 里
Lightroom 的 crs: 修图参数和其它命名空间；XML 损坏时拒绝覆盖并返回错误。
sidecar 命名与 LR 一致：<stem>.xmp；读取时兼容 <name>.<ext>.xmp。
"""

import os
import tempfile
import xml.etree.ElementTree as ET

NS = {
    "x": "adobe:ns:meta/",
    "rdf": "http://www.w3.org/1999/02/22-rdf-syntax-ns#",
    "xmp": "http://ns.adobe.com/xap/1.0/",
    "dc": "http://purl.org/dc/elements/1.1/",
    "crs": "http://ns.adobe.com/camera-raw-settings/1.0/",
    "photoshop": "http://ns.adobe.com/photoshop/1.0/",
    "lr": "http://ns.adobe.com/lightroom/1.0/",
    "exif": "http://ns.adobe.com/exif/1.0/",
    "tiff": "http://ns.adobe.com/tiff/1.0/",
    "aux": "http://ns.adobe.com/exif/1.0/aux/",
}
for _p, _u in NS.items():
    try:
        ET.register_namespace(_p, _u)
    except Exception:
        pass

_LABELS = {"red", "yellow", "green", "blue", "purple"}


def sidecar_paths(path):
    """候选 sidecar（canonical 在前）：<stem>.xmp、<full>.xmp。"""
    stem = os.path.splitext(path)[0] + ".xmp"
    full = path + ".xmp"
    return [stem] if full.lower() == stem.lower() else [stem, full]


def sidecar_path(path):
    return sidecar_paths(path)[0]


def _find(path):
    for p in sidecar_paths(path):
        if os.path.isfile(p):
            return p
    return None


def _parse(path):
    parser = ET.XMLParser(
        target=ET.TreeBuilder(insert_comments=True, insert_pis=True))
    return ET.parse(path, parser=parser)


def _has_ns(el, ns_uri):
    prefix = "{%s}" % ns_uri
    for e in el.iter():
        if isinstance(e.tag, str) and e.tag.startswith(prefix):
            return True
        for k in e.attrib:
            if k.startswith(prefix):
                return True
    return False


def read_meta(path):
    """读 sidecar。返回 {exists, path, rating, label, keywords, has_crs, error}。"""
    out = {"exists": False, "path": None, "rating": None, "label": "",
           "keywords": [], "has_crs": False, "error": None}
    sidecar = _find(path)
    if not sidecar:
        return out
    out["exists"] = True
    out["path"] = sidecar
    try:
        tree = _parse(sidecar)
    except Exception as e:
        out["error"] = str(e)
        return out
    root = tree.getroot()
    out["has_crs"] = _has_ns(root, NS["crs"])

    rating = None
    label = ""
    for desc in root.iter("{%s}Description" % NS["rdf"]):
        v = desc.get("{%s}Rating" % NS["xmp"])
        if v is not None:
            try:
                rating = int(float(v))
            except Exception:
                pass
        lv = desc.get("{%s}Label" % NS["xmp"])
        if lv:
            label = lv.strip()
    if label.lower() not in _LABELS:
        label = ""
    out["rating"] = rating
    out["label"] = label

    kws = []
    for subj in root.iter("{%s}subject" % NS["dc"]):
        for li in subj.iter("{%s}li" % NS["rdf"]):
            if li.text and li.text.strip():
                kws.append(li.text.strip())
    out["keywords"] = kws
    return out


def _ensure_rdf(root):
    rdf = root.find("{%s}RDF" % NS["rdf"])
    if rdf is None:
        rdf = ET.SubElement(root, "{%s}RDF" % NS["rdf"])
    return rdf


def _description(rdf):
    desc = rdf.find("{%s}Description" % NS["rdf"])
    if desc is None:
        desc = ET.SubElement(rdf, "{%s}Description" % NS["rdf"])
    if not desc.get("{%s}about" % NS["rdf"]):
        desc.set("{%s}about" % NS["rdf"], "")
    return desc


def _set_subject(desc, keywords):
    subj = desc.find("{%s}subject" % NS["dc"])
    if subj is None:
        subj = ET.SubElement(desc, "{%s}subject" % NS["dc"])
    for child in list(subj):
        subj.remove(child)
    bag = ET.SubElement(subj, "{%s}Bag" % NS["rdf"])
    for kw in keywords:
        li = ET.SubElement(bag, "{%s}li" % NS["rdf"])
        li.text = kw


def _new_tree():
    root = ET.Element("{%s}xmpmeta" % NS["x"], {"{%s}xmptk" % NS["x"]: "LensPilot"})
    rdf = _ensure_rdf(root)
    desc = _description(rdf)
    return ET.ElementTree(root), desc


def write_meta(path, rating=None, label=None, keywords=None, flag=None):
    """合并写入 Rating / Label / dc:subject。

    rating: 0..5；flag=-1（排除）时写 xmp:Rating=-1；flag=1 不改 Rating。
    label: 传 "" 表示清除；None 表示不改。
    keywords: 列表表示整组替换；None 表示不改。
    返回 {ok, path, created, error}；XML 损坏时 ok=False 且不落盘。
    """
    sidecar = _find(path)
    created = False
    if sidecar:
        try:
            tree = _parse(sidecar)
        except Exception as e:
            return {"ok": False, "path": sidecar, "created": False,
                    "error": f"sidecar 解析失败，未覆盖: {e}"}
        root = tree.getroot()
        rdf = root.find("{%s}RDF" % NS["rdf"])
        if rdf is None:
            return {"ok": False, "path": sidecar, "created": False,
                    "error": "sidecar 缺少 rdf:RDF，未覆盖"}
        desc = _description(rdf)
    else:
        tree, desc = _new_tree()
        sidecar = sidecar_path(path)
        created = True

    if flag == -1:
        desc.set("{%s}Rating" % NS["xmp"], "-1")
    elif rating is not None:
        r = max(0, min(5, int(rating)))
        desc.set("{%s}Rating" % NS["xmp"], str(r))

    if label is not None:
        lv = (label or "").strip()
        if lv.lower() in _LABELS:
            desc.set("{%s}Label" % NS["xmp"], lv[:1].upper() + lv[1:].lower())
        else:
            desc.attrib.pop("{%s}Label" % NS["xmp"], None)

    if keywords is not None:
        _set_subject(desc, [str(k).strip() for k in keywords if str(k).strip()])

    try:
        os.makedirs(os.path.dirname(sidecar) or ".", exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".lp_xmp_", suffix=".xmp",
                                   dir=os.path.dirname(sidecar) or ".")
        try:
            with os.fdopen(fd, "wb") as f:
                tree.write(f, encoding="utf-8", xml_declaration=True)
            os.replace(tmp, sidecar)
        except Exception:
            try:
                os.remove(tmp)
            except Exception:
                pass
            raise
    except Exception as e:
        return {"ok": False, "path": sidecar, "created": created, "error": str(e)}
    return {"ok": True, "path": sidecar, "created": created, "error": None}
