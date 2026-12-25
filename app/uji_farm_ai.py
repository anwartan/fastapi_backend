"""Uji massal pemahaman Farm AI memakai model dan database asli. MEMAKAI TOKEN.

Jalankan dari folder yang berisi folder `app`:
    python uji_farm_ai.py --jumlah 50      # coba dulu
    python uji_farm_ai.py --jumlah 1200
Hasil yang gagal ada di hasil_uji_farm_ai.csv.
"""
import argparse, csv, itertools, json, random, re, time

from dotenv import load_dotenv

load_dotenv()
from app.services.farm import agent, mcp_tools as T  # noqa: E402

AWAL = ["coba cek", "coba cekan", "tolong hitung", "paparkan", "sebutkan", "berapa", "brp", "kasih tau", "cek bro", ""]
EKOR = ["", " yg skrg aktif", " yg aktif skrgini", " dong", " sampai sekarang", " ya"]
PAKAN = ["jmlh makanan tiap jenis", "total masing masing jenis pakan", "setiap jenja makanan dan totalnya",
         "rincian pakan per jenis", "jenis makanan apa saja dan berapa kg", "mkanan utk tiap jenis makanan"]
REKAP = {"mati": ["jumlah ayam mati", "brp yg mati", "total kematian"],
         "telur": ["total telur", "jmlh butir telor", "produksi telur keseluruhan"]}


def soal():
    d = json.loads(T.daftar_kandang())
    hasil = []
    sasaran = []
    for kel, kunci, sebut in (("mini", "mini", ["mini {}", "kandang mini {}", "mink {}", "ayam mini {}"]),
                              ("kecil", "anak_ayam", ["anak ayam {}", "ayam kcl {}", "ayam kecil kelas {}"])):
        for kelas in sorted({str(x["kelas"]).strip() for x in d[kunci] if x.get("kelas")}):
            sasaran += [(s.format(kelas.lower()), "pakan_ayam_muda", {"kelompok": kel, "kelas": kelas}) for s in sebut]
    for k in d["kandang_besar"]:
        sasaran += [(s.format(k.lower()), "pakan_ayam_besar", {"kandang": k}) for s in ("kandang {}", "kdg {}")]
    for (sebut, tool, arg), a, p, e in itertools.product(sasaran, AWAL, PAKAN, EKOR):
        hasil.append((f"{a} {p} di {sebut}{e}".strip(), tool, arg))
    for (jenis, frasa), a, e in itertools.product(REKAP.items(), AWAL, EKOR):
        for f in frasa:
            hasil.append((f"{a} {f} ayam besar{e}".strip(), "rekap", {"jenis": [jenis], "kelompok": ["besar"]}))
    return hasil


def angka(teks):
    return [float(x.replace(".", "").replace(",", ".")) for x in re.findall(r"\d[\d.]*(?:,\d+)?", teks)]


def ada(nilai, daftar):
    return any(abs(nilai - x) <= max(0.6, nilai * 0.001) for x in daftar)


def periksa(tool, arg, jawaban, dipakai):
    if tool not in dipakai:
        return f"tool salah: {dipakai or 'tidak ada'}, harusnya {tool}"
    nums = angka(jawaban)
    if tool == "rekap":
        m = re.search(r"## Total \w+: ([\d.,]+)", T.rekap(**arg))
        return "" if not m or ada(angka(m[1])[0], nums) else f"total {m[1]} tidak ada di jawaban"
    varian = [arg]
    if arg.get("kelompok") == "mini":
        varian.append({**arg, "termasuk_masa_anak": False})
    salah = ""
    for v in varian:
        jenis = json.loads(getattr(T, tool)(**v)).get("total_kg_per_jenis", {})
        hilang = [f"{n}={kg}" for n, kg in jenis.items()
                  if not ada(kg, nums) or (len(n) < 15 and n.lower() not in jawaban.lower().replace("-", ""))]
        if not hilang:
            return ""
        salah = salah or "jenis/kg hilang atau beda: " + ", ".join(hilang)
    return salah


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--jumlah", type=int, default=50)
    n = ap.parse_args().jumlah
    semua = soal()
    pilih = random.Random(1).sample(semua, min(n, len(semua)))
    print(f"{len(semua)} variasi soal, diuji {len(pilih)}")
    dipakai: list[str] = []
    asli = agent._jalankan
    agent._jalankan = lambda nama, a: (dipakai.append(nama), asli(nama, a))[1]
    gagal = []
    for i, (q, tool, arg) in enumerate(pilih, 1):
        dipakai.clear()
        try:
            jawaban = agent.jawab(q, [], "uji-otomatis")[0]
            sebab = periksa(tool, arg, jawaban, dipakai)
        except Exception as exc:
            jawaban, sebab = "", f"error: {exc}"[:300]
            time.sleep(5)
        if sebab:
            gagal.append((q, sebab, jawaban))
        print(f"{i}/{len(pilih)} {'GAGAL' if sebab else 'ok'} | {q}", flush=True)
        with open("hasil_uji_farm_ai.csv", "w", newline="", encoding="utf-8") as f:
            csv.writer(f).writerows([("pertanyaan", "sebab", "jawaban"), *gagal])
    print(f"Lulus {len(pilih) - len(gagal)}/{len(pilih)}")


if __name__ == "__main__":
    main()
