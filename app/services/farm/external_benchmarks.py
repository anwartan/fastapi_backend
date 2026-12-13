"""Referensi eksternal terkurasi untuk membandingkan indikator peternakan.

Angka tidak diterapkan sebagai ambang universal. Jenis ayam, umur, strain,
sistem pemeliharaan, dan satuan pengukuran harus cocok sebelum perbandingan
numerik dapat dipakai untuk memberi level risiko.
"""

EXTERNAL_REFERENCES = [
    {
        "id": "ipwa-layer-kwi",
        "organization": "International Poultry Welfare Alliance (IPWA)",
        "title": "Key Welfare Indicators Reference Guide – Layer Chickens",
        "url": "https://www.poultrywelfare.org/files/IPWA%20Layer%20Chickens%20Guide%20V4_PUBLIC.pdf",
        "scope": "Ayam petelur; panduan pengukuran dan pemantauan mortalitas.",
        "finding": (
            "Mortalitas sebaiknya dipantau harian, mingguan, dan kumulatif; "
            "dibandingkan dengan histori flock, flock seumur, data farm, "
            "dan data industri. Dokumen ini tidak menetapkan satu rentang "
            "mortalitas universal karena bergantung pada spesies dan sistem produksi."
        ),
        "numeric_threshold": None,
        "source_date": "2022 (panduan V4 yang ditemukan)",
    },
    {
        "id": "usda-layer-reference",
        "organization": "USDA APHIS",
        "title": "Poultry Industry Manual – Egg Industry",
        "url": "https://www.aphis.usda.gov/animal_health/emergency_management/s/documents_manuals/poultry_ind_manual.pdf",
        "scope": "Ayam petelur; nilai historis dalam manual industri telur.",
        "finding": (
            "Manual menyebut kisaran mortalitas mingguan sekitar 0,05% pada "
            "layer muda hingga pertengahan umur dan sampai 0,18% pada flock "
            "lebih tua; 0,15–0,20% per minggu disebut sebagai sinyal tindakan "
            "diagnostik pada layer muda hingga pertengahan umur. Angka ini "
            "khusus layer dan dokumen tahun 2013, bukan standar universal terkini."
        ),
        "numeric_threshold": {
            "unit": "persen populasi per minggu",
            "young_to_mid_age_typical_upper": 0.05,
            "older_flock_reference_upper": 0.18,
            "young_to_mid_age_diagnostic_signal": [0.15, 0.20],
            "apply_only_if": "Jenis ayam layer dan kelompok umur sudah terverifikasi.",
        },
        "source_date": "2013",
    },
    {
        "id": "aviagen-ross-2025",
        "organization": "Aviagen",
        "title": "Ross Broiler Management Handbook 2025",
        "url": "https://tmea.staging.aviagen.com/assets/Tech_Center/Ross_Broiler/Aviagen-ROSS-Broiler-Handbook-EN.pdf",
        "scope": "Broiler Ross; pencatatan performa dan mortalitas.",
        "finding": (
            "Mortalitas perlu dicatat harian, mingguan, dan kumulatif; "
            "catatan 7 hari pertama diberi perhatian khusus. Referensi ini "
            "tidak boleh dipakai untuk memberi ambang numerik pada jenis ayam lain."
        ),
        "numeric_threshold": None,
        "source_date": "2025",
    },
]


def build_external_comparison(*, mortality_7d: int | None,
                              population: int | None,
                              population_date: str | None) -> dict:
    """Bangun konteks perbandingan luar tanpa memaksakan benchmark yang salah."""
    rate = None
    if mortality_7d is not None and population and population > 0:
        rate = round((mortality_7d / population) * 100, 4)

    return {
        "status": "perlu_kecocokan_jenis_dan_umur",
        "mortalitas_7_hari": {
            "jumlah_mati": mortality_7d,
            "populasi_pembanding": population,
            "tanggal_populasi": population_date,
            "persentase": rate,
            "satuan": "% populasi per 7 hari",
        },
        "kesimpulan": (
            "Persentase mortalitas 7 hari dihitung dari jumlah kematian "
            "7 hari dibagi populasi tercatat terbaru. Angka ini belum "
            "dibandingkan dengan ambang numerik eksternal karena jenis "
            "produksi dan umur flock belum dipastikan per kelompok. "
            "Perbandingan yang salah jenis/umur dapat menghasilkan alarm palsu."
        ),
        "referensi": EXTERNAL_REFERENCES,
    }
