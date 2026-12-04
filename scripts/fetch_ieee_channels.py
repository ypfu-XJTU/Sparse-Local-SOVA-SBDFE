import urllib.request
import os
import zipfile

URLS = {
    # IEEE 802.3ck (112G PAM-4, Nyquist = 26.56 / 28 GHz)
    "ck_tracy_orthoBP.zip": "https://www.ieee802.org/3/ck/public/tools/backplane/tracy_3ck_02_0119_orthoBP.zip",
    "ck_kareti_bp.zip": "https://www.ieee802.org/3/ck/public/tools/backplane/kareti_3ck_01_1118_backplane.zip",
    "ck_heck_20dB.zip": "https://www.ieee802.org/3/ck/public/tools/backplane/heck_3ck_01a_1118_cable_BKP_20dB.zip",
    "ck_heck_28dB.zip": "https://www.ieee802.org/3/ck/public/tools/backplane/heck_3ck_01a_1118_cable_BKP_28dB.zip",
    "ck_mellitz_ideal.zip": "https://www.ieee802.org/3/ck/public/tools/backplane/mellitz_3ck_adhoc_02_072518_channels.zip",
    "ck_rabinovich_c2c.zip": "https://www.ieee802.org/3/ck/public/tools/c2c/rabinovich_3ck_informal_08162019.zip",
    # IEEE 802.3dj (200G/224G PAM-4, Nyquist = 53.125 / 56 GHz)
    "dj_mellitz_c2c.zip": "https://www.ieee802.org/3/dj/public/tools/c2c/mellitz_3dj_04_2303.zip",
    "dj_shanbhag_kr.zip": "https://www.ieee802.org/3/dj/public/tools/KR/shanbhag_3dj_02_2305.zip",
    "dj_shanbhag_c2m.zip": "https://www.ieee802.org/3/dj/public/tools/c2m/shanbhag_3dj_03_2305.zip",
    "dj_heck_c2c.zip": "https://www.ieee802.org/3/dj/public/tools/c2c/heck_3dj_02_2403.zip",
}

print("=== Checking archive sizes ===")
sizes = {}
for name, url in URLS.items():
    req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            cl = int(r.headers.get("Content-Length", -1))
            sizes[name] = cl
            print(f"  {name:24s} : {cl/1e6:7.2f} MB  ({r.status})")
    except Exception as e:
        print(f"  {name:24s} : ERROR {e}")

repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
raw_dir = os.path.join(repo_root, "channels", "raw")
os.makedirs(raw_dir, exist_ok=True)

# Download clean compact archives (<= 35 MB each) covering both 802.3ck and 802.3dj
selected = [
    "ck_tracy_orthoBP.zip",
    "ck_mellitz_ideal.zip",
    "ck_heck_20dB.zip",
    "ck_heck_28dB.zip",
    "ck_rabinovich_c2c.zip",
    "dj_mellitz_c2c.zip",
    "dj_shanbhag_kr.zip",
    "dj_shanbhag_c2m.zip",
    "dj_heck_c2c.zip",
]
# Also add ck_kareti_bp if small
if 0 < sizes.get("ck_kareti_bp.zip", 9e9) < 35e6:
    selected.insert(1, "ck_kareti_bp.zip")

print("\n=== Downloading compact archives (<= 35 MB) ===")
for name in selected:
    sz = sizes.get(name, -1)
    if sz <= 0 or sz > 35e6:
        print(f"  SKIP {name} (size={sz/1e6:.2f} MB)")
        continue
    dst = os.path.join(raw_dir, name)
    if not os.path.exists(dst) or os.path.getsize(dst) != sz:
        print(f"  Downloading {name} ({sz/1e6:.2f} MB)...")
        urllib.request.urlretrieve(URLS[name], dst)
    else:
        print(f"  Cached {name}")
    # Inspect .s4p contents
    try:
        with zipfile.ZipFile(dst) as zf:
            s4ps = [n for n in zf.namelist() if n.lower().endswith(".s4p") and "__MACOSX" not in n]
            print(f"    -> {len(s4ps)} .s4p files; sample: {s4ps[:6]}")
    except Exception as e:
        print(f"    -> unzip inspect err: {e}")
