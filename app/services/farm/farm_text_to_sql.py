# from __future__ import annotations

# import json
# import logging
# import os
# import re
# from typing import Any

# from app.services.farm.farm_ai_service import ask_farm_ai
# from app.services.farm import self_learning as belajar

# logger = logging.getLogger("farm_ai.text_to_sql")
# ALLOWED_DOMAINS = {"ayam", "telur", "pakan", "referensi"}
# ALLOWED_METRICS = {
#     "produksi_telur": "telur",
#     "konsumsi_pakan": "pakan",
#     "populasi_kesehatan_siklus": "ayam",
#     "referensi_operasional": "referensi",
# }

# # Stable planner prefix. The model returns a constrained query plan, never executable SQL.
# # SQLAlchemy in farm_query_engine compiles this plan into parameterized SELECT statements.
# FARM_SQL_PLANNER_PROMPT = r"""Kamu adalah mesin Text-to-SQL untuk database operasional Farm peternakan ayam.
# Tugasmu menerjemahkan pertanyaan pengguna menjadi SATU query SQL SELECT MySQL yang dapat dieksekusi. Jangan menjawab pertanyaan. Jangan membuat JSON. Keluarkan SQL saja.

# BATAS KEAMANAN WAJIB:
# 1. Hanya SELECT. Dilarang INSERT, UPDATE, DELETE, REPLACE, UPSERT, CREATE, ALTER, DROP, TRUNCATE, CALL, SET, USE, GRANT, LOCK, INTO OUTFILE, dan multi-statement.
# 2. Hanya tabel/kolom pada allowlist. Jangan menebak skema lain dan jangan mengakses database Kafe/CoffeeDay.
# 3. Jangan gunakan SELECT *. Pilih kolom yang dibutuhkan saja; COUNT(*) diperbolehkan.
# 4. Semua nilai filter teks/tanggal wajib named parameter, bukan literal. Parameter yang tersedia: :start_date, :end_date, :kandang. Jangan membuat parameter lain.
# 5. Untuk tabel transaksi (telurpro, ayamklr, ayamvaksin, inpayamini, inpharanakayam, ketayammkn, harga), gunakan :start_date dan :end_date. Untuk tabel tanggal masuk/snapshot (ayammini, mskanakayam, perubahandataayam), gunakan setidaknya :end_date. Jangan menulis tanggal literal.
# 6. Jika pertanyaan menyebut satu kandang, gunakan :kandang pada kolom Kandang setelah relasi yang benar. Jika tidak menyebut kandang, jangan batasi ke satu kandang.
# 7. Batasi detail maksimum 1000 baris. Histori panjang harus diagregasi di MariaDB per bulan/tahun, bukan mengambil seluruh baris mentah.
# 7a. Jika pertanyaan meminta perbandingan, semua kandang, atau kandang seumuran, jangan membatasi query hanya ke kandang target; data kandidat pembanding harus ikut diambil.
# 8. Jangan gabungkan tabel tanpa relasi yang tercantum. Jangan menghitung satu catatan vaksin/obat lebih dari sekali. Jika jalur ID menunjuk ke beberapa kandang, keluarkan sebagai ambigu/tidak terpetakan, jangan gandakan.
# 9. Populasi sekarang memakai JmlhSkrg terbaru dari perubahandataayam per ayam.ID, bukan JmlhAwal.
# 10. Telurpro.Jmlh adalah butir; Telurpro.Persen adalah persen dari database.
# 11. InpAyamini.JmlhMkn, InpHarAnakAyam.Makanan, dan Ayammkn.Jmlh/Jmlh1 dinyatakan kg.
# 12. Standar produksi telur ada di datapebanding: Week umur (minggu), Day umur (hari), Egg telur per 1 ekor, Persen persentase produksi. Butir standar = populasi x Persen / 100.
# 13. Standard.Day1-Day2 adalah rentang umur pakan; Makan1 dan Makan2 adalah standar pakan gram. Jangan mencampur Standard (pakan) dengan datapebanding (produksi).
# 14. Jika tidak ada query aman dari skema ini, keluarkan persis: SELECT 1 AS query_not_supported LIMIT 1.

# ALLOWLIST TABEL DAN KOLOM:
# - ayam(ID, id_mini, Kandang, Indexing, Jenisayam)
# - ayammini(ID, id_kcl, Tgl, Jenis, Jmlh, Ket, JenisAyam, Kelas, PosAyamMini)
# - mskanakayam(ID, TglMsk, Jmlh, Bonus, Jenis, Ket, Bibit, PosAyamKcl, Kelas, PosAyamMini, PosAyamBsr, JenisAyam)
# - ayamklr(ID, Tgl, Bulan, mati, sakit, jual, ket)
# - ayamvaksin(id_kcl, id_mini, id_bsr, Tgl, Vaksin, Obat, BiayaVaksin, BiayaObat, PerVaksin, KetUmum, PerObat)
# - telurpro(ID, Tgl, bulan, Jmlh, Persen, Minggu)
# - inpayamini(ID, Tgl, JmlhMkn, JmlhKlr, Ket, JmlhJual, Makanan2, Jmlh2)
# - inpharanakayam(ID, Tgl, Mati, Jenis2, Ket, Makanan, Jmlh2)
# - ketayammkn(ID_ayam, Tgl, Jenis)
# - datapebanding(Week, Day, Egg, Persen) -- standar produksi telur menurut umur
# - standard(No, Day1, Day2, Makan1, Makan2) -- standar pakan gram
# - ayammkn(ID, Tgl, Bulan, Jmlh, Jns1, Jmlh1) -- ID ke ayam.ID; jumlah pakan dalam kg
# - harga(Tgl, Harga, Ket, Jenis)
# - datakandang(ID, Kandang, kapasitas)
# - perubahandataayam(ID, Tgl, Bulan, JmlhAwal, JmlhSkrg, Ket, Bulan1)

# RELASI YANG DIIZINKAN:
# - ayam.id_mini = ayammini.ID
# - ayammini.id_kcl = mskanakayam.ID
# - ayamklr.ID = ayam.ID
# - telurpro.ID = ayam.ID
# - ayamvaksin.id_bsr = ayam.ID
# - ayamvaksin.id_mini = ayammini.ID
# - ayamvaksin.id_kcl = mskanakayam.ID
# - inpayamini.ID = ayammini.ID
# - inpharanakayam.ID = mskanakayam.ID
# - ketayammkn.ID_ayam = ayam.ID
# - perubahandataayam.ID = ayam.ID
# - datakandang.Kandang = ayam.Kandang

# PANDUAN QUERY:
# - Vaksin/obat per kandang harus memetakan tiga jalur: id_bsr -> ayam.ID; id_mini -> ayammini.ID -> ayam.id_mini; id_kcl -> mskanakayam.ID -> ayammini.id_kcl -> ayam.id_mini. Pastikan satu catatan hanya dihitung sekali dan hanya bila kandangnya tunggal.
# - Umur/seumuran dihitung dari Mskanakayam.TglMsk. Gunakan ayam.id_mini -> ayammini.ID -> ayammini.id_kcl -> mskanakayam.ID. Jangan menyimpulkan umur dari nomor kandang.
# - Gunakan Ayammkn untuk konsumsi pakan ayam besar dan Standard untuk standar pakan. Jangan gunakan tabel di luar allowlist.
# - Untuk analisis lintas tahun, gunakan YEAR(Tgl) dan MONTH(Tgl) atau fungsi agregasi setara tanpa literal string format.
# - Jangan menganggap data yang tidak ada sebagai nol.

# KELUARAN: tepat satu SQL SELECT MySQL. Tanpa markdown, komentar, atau penjelasan."""

# # ---------------------------------------------------------------------------
# # Generative Text-to-SQL: model writes SQL, SQLGlot validates it, SQLAlchemy
# # executes it with bound parameters on the Farm SessionDB1 connection only.
# # Fail closed when SQLGlot is not installed or a query violates the allowlist.
# # ---------------------------------------------------------------------------

# FARM_SQL_TABLES: dict[str, set[str]] = {
#     "ayam": {"id", "id_mini", "kandang", "indexing", "jenisayam"},
#     "ayammini": {"id", "id_kcl", "tgl", "jenis", "jmlh", "ket", "jenisayam", "kelas", "posayammini"},
#     "mskanakayam": {"id", "tglmsk", "jmlh", "bonus", "jenis", "ket", "bibit", "posayamkcl", "kelas", "posayammini", "posayambsr", "jenisayam"},
#     "ayamklr": {"id", "tgl", "bulan", "mati", "sakit", "jual", "ket"},
#     "ayamvaksin": {"id_kcl", "id_mini", "id_bsr", "tgl", "vaksin", "obat", "biayavaksin", "biayaobat", "pervaksin", "ketumum", "perobat"},
#     "telurpro": {"id", "tgl", "bulan", "jmlh", "persen", "minggu"},
#     "inpayamini": {"id", "tgl", "jmlhmkn", "jmlhklr", "ket", "jmlhjual", "makanan2", "jmlh2"},
#     "inpharanakayam": {"id", "tgl", "mati", "jenis2", "ket", "makanan", "jmlh2"},
#     "ketayammkn": {"id_ayam", "tgl", "jenis"},
#     "datapebanding": {"week", "day", "egg", "persen"},
#     "standard": {"no", "day1", "day2", "makan1", "makan2"},
#     "ayammkn": {"id", "tgl", "bulan", "jmlh", "jns1", "jmlh1"},
#     "harga": {"tgl", "harga", "ket", "jenis"},
#     "datakandang": {"id", "kandang", "kapasitas"},
#     "perubahandataayam": {"id", "tgl", "bulan", "jmlhawal", "jmlhskrg", "ket", "bulan1"},
# }

# _BUILTIN_TABLES = frozenset(FARM_SQL_TABLES)
# _KEY_COLUMNS = {"id", "kandang", "id_ayam", "id_mini", "id_kcl", "id_bsr"}

# FARM_SQL_ALLOWED_JOIN_EDGES = {
#     frozenset((("ayam", "id_mini"), ("ayammini", "id"))),
#     frozenset((("ayammini", "id_kcl"), ("mskanakayam", "id"))),
#     frozenset((("ayamklr", "id"), ("ayam", "id"))),
#     frozenset((("telurpro", "id"), ("ayam", "id"))),
#     frozenset((("ayamvaksin", "id_bsr"), ("ayam", "id"))),
#     frozenset((("ayamvaksin", "id_mini"), ("ayammini", "id"))),
#     frozenset((("ayamvaksin", "id_kcl"), ("mskanakayam", "id"))),
#     frozenset((("inpayamini", "id"), ("ayammini", "id"))),
#     frozenset((("inpharanakayam", "id"), ("mskanakayam", "id"))),
#     frozenset((("ketayammkn", "id_ayam"), ("ayam", "id"))),
#     frozenset((("ayammkn", "id"), ("ayam", "id"))),
#     frozenset((("perubahandataayam", "id"), ("ayam", "id"))),
#     frozenset((("datakandang", "kandang"), ("ayam", "kandang"))),
# }

# FARM_SQL_PROMPT = r"""Kamu adalah penerjemah bahasa alami ke SQL MySQL read-only untuk database Farm.
# Ikuti skema, relasi, aturan satu-kandang, satuan, dan larangan pada instruksi sistem.
# Buat satu SELECT paling ringkas yang menjawab pertanyaan. Pilih kolom yang dibutuhkan saja.
# Gunakan alias tabel pendek yang konsisten. Tabel transaksi memakai :start_date dan :end_date; tabel snapshot/umur minimal memakai :end_date.
# Gunakan :kandang jika pengguna meminta satu kandang secara khusus. Jika pertanyaan meminta perbandingan, semua kandang, atau kandang seumuran, jangan membatasi query hanya ke kandang target. Nilai filter tidak boleh ditulis literal. Untuk cek teks terisi, gunakan LENGTH(TRIM(kolom)) > 0, bukan literal string kosong.
# Untuk histori lebih dari 45 hari, utamakan agregasi bulanan/tahunan di SQL.
# Jangan gunakan SELECT *, CTE, UNION, fungsi buatan sendiri, atau statement selain SELECT.
# Gunakan hanya relasi yang diizinkan dan batasi detail maksimum 1000 baris.
# Keluarkan SQL saja, tanpa markdown, komentar, atau penjelasan."""



# def _local_plan(question: str) -> dict[str, Any]:
#     q = re.sub(r"\s+", " ", (question or "").lower()).strip()
#     domains: set[str] = set()
#     metrics: set[str] = set()
#     general_knowledge = any(q.startswith(prefix) for prefix in ("apa itu ", "jelaskan ", "apa fungsi ", "apa manfaat "))
#     has_operational_scope = any(term in q for term in (
#         "kandang", "riwayat", "catatan", "berapa kali", "sudah diberikan", "sudah dilakukan",
#         "data", "populasi", "produksi", "periode", "tanggal", "perbandingan",
#     ))
#     if general_knowledge and not has_operational_scope:
#         return {
#             "use_database": False, "domains": [], "metrics": [],
#             "granularity": "summary", "reason": "Pertanyaan pengetahuan umum; tidak perlu query database Farm.",
#             "planner": "local_general_knowledge",
#         }
#     if any(x in q for x in ("telur", "produksi", "butir", "papan", "ikat", "persen produksi")):
#         domains.add("telur")
#         metrics.add("produksi_telur")
#     # Kata analitik/perbandingan juga pertanyaan operasional (termasuk pertanyaan lanjutan
#     # singkat seperti "naik atau turun?" atau "bandingkan dengan yang lain").
#     if any(x in q for x in (
#         "naik", "turun", "menurun", "meningkat", "anjlok", "tren", "banding",
#         "rata-rata", "rata rata", "di bawah", "dibawah", "kenapa", "mengapa",
#     )) and not general_knowledge:
#         domains.update({"telur", "ayam", "pakan"})
#         metrics.update({"produksi_telur", "populasi_kesehatan_siklus", "konsumsi_pakan"})
#     if any(x in q for x in ("pakan", "makan", "konsumsi", "feed", "gram per ekor")):
#         domains.add("pakan")
#         metrics.add("konsumsi_pakan")
#     if any(x in q for x in ("mati", "kematian", "sakit", "jual", "populasi", "jumlah ayam", "vaksin", "obat", "umur", "seumuran", "anak ayam", "masuk bibit")):
#         domains.add("ayam")
#         metrics.add("populasi_kesehatan_siklus")
#     if any(x in q for x in ("harga", "biaya", "kapasitas", "standar", "benchmark", "referensi")):
#         domains.add("referensi")
#         metrics.add("referensi_operasional")

#     broad = any(x in q for x in ("analisis lengkap", "kondisi kandang", "performa kandang", "secara keseluruhan", "semua data", "analisis keseluruhan"))
#     if "kandang" in q and any(x in q for x in ("analisis", "analisa", "bagaimana", "kenapa", "mengapa", "evaluasi", "kondisi", "performa")):
#         broad = True
#     if "per kandang" in q:
#         domains.add("ayam")
#         metrics.add("populasi_kesehatan_siklus")
#     if any(x in q for x in ("seumuran", "sama umur", "bandingkan kandang", "perbandingan kandang")):
#         domains.update({"ayam", "telur", "pakan"})
#         metrics.update({"populasi_kesehatan_siklus", "produksi_telur", "konsumsi_pakan"})
#     if broad:
#         domains.update({"ayam", "telur", "pakan"})
#         metrics.update({"populasi_kesehatan_siklus", "produksi_telur", "konsumsi_pakan"})
#     if not domains:
#         return {
#             "use_database": False, "domains": [], "metrics": [],
#             "granularity": "summary", "reason": "Pertanyaan tidak membutuhkan data operasional Farm.",
#             "planner": "local_intent",
#         }
#     long_period = bool(re.search(r"\b(\d+)\s*(tahun|bulan)\b", q))
#     return {
#         "use_database": True,
#         "domains": sorted(domains),
#         "metrics": sorted(metrics),
#         "granularity": "monthly" if long_period else "daily",
#         "reason": "Domain awal dipilih secara lokal; query SQL generatif akan menentukan tabel/kolom yang diperlukan.",
#         "planner": "local_intent",
#     }


# def plan_farm_query(question: str, *, allow_model: bool = True) -> dict[str, Any]:
#     """Choose initial context domains locally; actual SQL is generated separately after confirmation."""
#     plan = _local_plan(question)
#     if plan.get("use_database") or not allow_model or plan.get("planner") == "local_general_knowledge":
#         return plan
#     q = (question or "").lower()
#     farm_terms = ("kandang", "ayam", "ternak", "bibit", "produksi", "telur", "pakan", "populasi", "vaksin", "obat", "seumuran", "umur", "stok", "gudang", "data", "jumlah", "total")
#     if any(term in q for term in farm_terms) or re.search(r"\b\d{1,3}[a-z]?\b", q):
#         plan.update({
#             "use_database": True,
#             "domains": ["ayam", "pakan", "telur"],
#             "metrics": ["populasi_kesehatan_siklus", "konsumsi_pakan", "produksi_telur"],
#             "granularity": "daily",
#             "reason": "Pertanyaan terdeteksi sebagai operasional Farm; SQL generatif akan menentukan query spesifik.",
#             "planner": "local_operational_fallback",
#         })
#     return plan


# def generate_farm_sql(question: str, start_date: str, end_date: str, selected_house: str | None = None,
#                       extra_schema: str = "", rules: list[str] | None = None, error: str = "") -> tuple[str, dict[str, Any], str]:
#     """Ask the configured Farm provider for a real SQL SELECT statement."""
#     if not os.getenv("FARM_OPENAI_API_KEY") or not os.getenv("FARM_OPENAI_MODEL"):
#         raise RuntimeError("Konfigurasi provider Farm AI belum tersedia untuk Text-to-SQL.")
#     dynamic = {
#         "pertanyaan": question.strip(),
#         "periode": {"mulai": start_date, "sampai": end_date},
#         "kandang_terpilih": selected_house,
#         "instruksi_parameter": "Gunakan :start_date dan :end_date; :kandang hanya jika kandang terpilih tidak null.",
#     }
#     if rules:
#         dynamic["aturan_dari_pengguna"] = rules
#     if error:
#         dynamic["perbaiki_query_gagal"] = error[:400]
#     raw, usage, model = ask_farm_ai([
#         {"role": "system", "content": FARM_SQL_PLANNER_PROMPT + "\n\n" + FARM_SQL_PROMPT + extra_schema},
#         {"role": "user", "content": json.dumps(dynamic, ensure_ascii=False)},
#     ])
#     sql = (raw or "").strip()
#     sql = re.sub(r"^```(?:sql)?\s*|\s*```$", "", sql, flags=re.IGNORECASE).strip()
#     return sql, usage or {}, str(model or "")


# def validate_farm_sql(sql: str) -> tuple[str, set[str]]:
#     """Parse and validate a single read-only query. Raises on every unsafe construct."""
#     if not isinstance(sql, str) or not sql.strip() or len(sql) > 12000:
#         raise ValueError("SQL kosong atau terlalu panjang.")
#     if "--" in sql or "/*" in sql or "*/" in sql or "#" in sql:
#         raise ValueError("Komentar SQL tidak diizinkan.")
#     try:
#         import sqlglot
#         from sqlglot import exp
#     except ImportError as exc:
#         raise RuntimeError("Dependensi sqlglot belum terpasang. Jalankan pip install -r farm_ai_sql_dependencies.txt.") from exc

#     statements = sqlglot.parse(sql, read="mysql")
#     if len(statements) != 1 or statements[0] is None:
#         raise ValueError("Hanya satu statement SQL yang diizinkan.")
#     tree = statements[0]
#     if not isinstance(tree, exp.Select):
#         raise ValueError("Hanya SELECT yang diizinkan.")
#     forbidden_types = tuple(
#         cls for cls in (
#             getattr(exp, "Insert", None), getattr(exp, "Update", None), getattr(exp, "Delete", None),
#             getattr(exp, "Create", None), getattr(exp, "Drop", None), getattr(exp, "Alter", None),
#             getattr(exp, "Command", None), getattr(exp, "Into", None), getattr(exp, "Lock", None),
#             getattr(exp, "Copy", None), getattr(exp, "Transaction", None), getattr(exp, "Set", None),
#             getattr(exp, "Use", None), getattr(exp, "Merge", None), getattr(exp, "Union", None),
#             getattr(exp, "CTE", None), 
#             getattr(exp, "Offset", None),
#         ) if cls is not None
#     )
#     if any(isinstance(node, forbidden_types) for node in tree.walk()):
#         raise ValueError("Query memuat konstruksi SQL yang tidak diizinkan.")

#     allowed_functions = {
#         "COUNT", "SUM", "AVG", "MIN", "MAX", "COALESCE", "CAST", "YEAR", "MONTH",
#         "DAY", "DATE", "ROUND", "ABS", "IF", "IFNULL", "NULLIF", "LOWER", "UPPER",
#         "LENGTH", "TRIM", "CONCAT", "LEFT", "RIGHT", "STR_TO_DATE", "DATE_FORMAT",
#         "DATEDIFF", "TIMESTAMPDIFF", "SUBSTRING", "REPLACE", "CEIL", "FLOOR", "WEEK", "CASE", "DATE_ADD", "DATE_SUB", "GREATEST", "LEAST",
#     }
#     func_base = getattr(exp, "Func", None)
#     if func_base is not None:
#         for function_node in tree.find_all(func_base):
#             try:
#                 function_name = str(function_node.sql_name()).upper()
#             except Exception:
#                 function_name = ""
#             if function_name not in allowed_functions:
#                 raise ValueError(f"Fungsi SQL tidak diizinkan: {function_name or type(function_node).__name__}.")

#     for star_node in tree.find_all(exp.Star):
#         if not isinstance(star_node.parent, exp.Count):
#             raise ValueError("SELECT * tidak diizinkan; COUNT(*) tetap diperbolehkan.")

#     table_aliases: dict[str, str] = {}
#     used_tables: set[str] = set()
#     for table in tree.find_all(exp.Table):
#         name = (table.name or "").lower()
#         if name not in FARM_SQL_TABLES:
#             raise ValueError(f"Tabel di luar allowlist: {name or '(kosong)'}.")
#         if table.db or table.catalog:
#             raise ValueError("Nama database/schema eksplisit tidak diizinkan.")
#         alias = (table.alias_or_name or name).lower()
#         if alias in table_aliases:
#             raise ValueError(f"Alias tabel ganda tidak diizinkan: {alias}.")
#         table_aliases[alias] = name
#         used_tables.add(name)
#     if not used_tables:
#         raise ValueError("Query harus membaca minimal satu tabel Farm yang diizinkan.")

#     for column in tree.find_all(exp.Column):
#         col_name = (column.name or "").lower()
#         if not col_name:
#             raise ValueError("Nama kolom kosong.")
#         if column.table:
#             table_name = table_aliases.get(column.table.lower())
#             if not table_name:
#                 raise ValueError(f"Alias tabel tidak dikenal: {column.table}.")
#             if col_name not in FARM_SQL_TABLES[table_name]:
#                 raise ValueError(f"Kolom {table_name}.{col_name} tidak diizinkan.")
#         else:
#             candidates = [t for t in used_tables if col_name in FARM_SQL_TABLES[t]]
#             if len(candidates) != 1:
#                 raise ValueError(f"Kolom {col_name} harus diberi alias tabel karena ambigu/tidak dikenal.")

#     for join in tree.find_all(exp.Join):
#         right_tables = [t for t in join.this.find_all(exp.Table)] if hasattr(join.this, "find_all") else []
#         right_names = {(table.name or "").lower() for table in right_tables}
#         on_expression = join.args.get("on")
#         if len(right_names) != 1 or not on_expression:
#             raise ValueError("JOIN harus memiliki satu tabel tujuan dan kondisi ON eksplisit.")
#         equalities = list(on_expression.find_all(exp.EQ))
#         if not equalities:
#             raise ValueError("JOIN wajib memakai relasi kolom yang diizinkan.")

#         def validate_join_node(node: Any) -> None:
#             if isinstance(node, exp.And):
#                 validate_join_node(node.this)
#                 validate_join_node(node.expression)
#                 return
#             if isinstance(node, exp.Paren):
#                 validate_join_node(node.this)
#                 return
#             if not isinstance(node, exp.EQ):
#                 raise ValueError("ON JOIN hanya boleh berisi relasi kolom yang digabung dengan AND.")
#             left_expr, right_expr = node.this, node.expression
#             if not isinstance(left_expr, exp.Column) or not isinstance(right_expr, exp.Column):
#                 raise ValueError("Kondisi JOIN hanya boleh membandingkan kolom yang berelasi.")
#             left_table = table_aliases.get((left_expr.table or "").lower())
#             right_table = table_aliases.get((right_expr.table or "").lower())
#             if not left_table or not right_table:
#                 raise ValueError("Kolom JOIN harus memakai alias tabel yang jelas.")
#             edge = frozenset(((left_table, left_expr.name.lower()), (right_table, right_expr.name.lower())))
#             # Tabel yang ditemukan otomatis boleh di-JOIN lewat kolom kunci.
#             dynamic_edge = (
#                 (left_table not in _BUILTIN_TABLES or right_table not in _BUILTIN_TABLES)
#                 and {left_expr.name.lower(), right_expr.name.lower()} <= _KEY_COLUMNS
#             )
#             if edge not in FARM_SQL_ALLOWED_JOIN_EDGES and not dynamic_edge:
#                 raise ValueError("JOIN memuat relasi yang tidak terdaftar di database Farm.")

#         validate_join_node(on_expression)

#     allowed_params = {"start_date", "end_date", "kandang"}
#     params = set(re.findall(r"(?<!:):([A-Za-z_][A-Za-z0-9_]*)", sql))
#     if not params.issubset(allowed_params):
#         raise ValueError("SQL menggunakan parameter yang tidak dikenal.")
#     transaction_date_tables = used_tables.intersection({
#         "telurpro", "ayamvaksin", "ayamklr", "inpayamini", "inpharanakayam",
#         "ketayammkn", "harga",
#     })
#     snapshot_date_tables = used_tables.intersection({"perubahandataayam", "ayammini", "mskanakayam"})
#     if transaction_date_tables and not {"start_date", "end_date"}.issubset(params):
#         raise ValueError("Query transaksi wajib memakai parameter :start_date dan :end_date.")
#     if snapshot_date_tables and "end_date" not in params:
#         raise ValueError("Query umur/populasi wajib memakai parameter :end_date.")

#     limit = tree.args.get("limit")
#     if limit is None:
#         tree.set("limit", exp.Limit(expression=exp.Literal.number(1000)))
#     else:
#         try:
#             limit_value = int(limit.expression.this)
#         except (TypeError, ValueError, AttributeError):
#             raise ValueError("LIMIT harus berupa angka literal.")
#         if limit_value < 1:
#             raise ValueError("LIMIT harus lebih besar dari nol.")
#         if limit_value > 1000:
#             limit.set("expression", exp.Literal.number(1000))

#     normalized = tree.sql(dialect="mysql")
#     return normalized, params


# def execute_generated_farm_sql(session: Any, question: str, period: dict[str, Any], selected_house: dict[str, Any] | None = None,
#                              user_key: str = "") -> dict[str, Any]:
#     """Generate, validate, and execute SQL using bound values on Farm's session."""
#     from sqlalchemy import text
#     try:
#         import sqlglot  # noqa: F401 - fail before spending a provider call if validator is missing
#     except ImportError as exc:
#         raise RuntimeError("Dependensi sqlglot belum terpasang. Jalankan pip install -r farm_ai_sql_dependencies.txt.") from exc
#     start = str(period.get("start") or period.get("mulai") or "")
#     end = str(period.get("end") or period.get("sampai") or "")
#     house_name = str((selected_house or {}).get("kandang") or "").strip() or None
#     q = re.sub(r"\s+", " ", (question or "").lower())
#     comparison_intent = any(term in q for term in (
#         "seumuran", "sama umur", "banding", "perbandingan",
#         "semua kandang", "seluruh kandang", "per kandang", "antar kandang",
#         "kandang lain", "kandang yang lain", " vs ", "versus", "rata-rata farm", "rata rata farm",
#     ))
#     if comparison_intent:
#         house_name = None
#     found = belajar.discover_tables(session, set(_BUILTIN_TABLES))
#     for name, (_, columns) in found.items():
#         FARM_SQL_TABLES[name] = {column.lower() for column in columns}
#     rules = belajar.load_rules(session, user_key) if user_key else []
#     # Aturan pribadi ikut menjadi bagian kunci, agar resep tidak tertukar antar aturan.
#     key = belajar.question_key(question, house_name, " ".join(rules))

#     def run(sql: str) -> tuple[str, list[dict[str, Any]]]:
#         validated_sql, names = validate_farm_sql(sql)
#         values = {"start_date": start, "end_date": end, "kandang": house_name}
#         if "kandang" in names and not house_name:
#             raise ValueError("SQL meminta filter kandang, tetapi nama kandang belum terverifikasi.")
#         result = session.execute(text(validated_sql), {name: values[name] for name in names})
#         return validated_sql, [dict(row) for row in result.mappings().fetchmany(1001)]

#     def done(validated_sql, fetched, usage, model, engine) -> dict[str, Any]:
#         rows = fetched[:300]
#         return {
#             "status": "ok", "engine": engine, "model": model, "planner_usage": usage,
#             "sql": validated_sql, "row_count": len(rows), "rows": rows,
#             "truncated": len(fetched) > len(rows), "read_only": True,
#         }

#     recipe = belajar.find_recipe(session, key)
#     if recipe:
#         try:
#             return done(*run(recipe), {}, "resep-tersimpan", "learned_recipe")
#         except Exception:
#             session.rollback()
#             belajar.forget_recipe(session, key)

#     error, usage_total = "", {}
#     for attempt in (1, 2):  # percobaan kedua: model memperbaiki query yang gagal
#         session.commit()
#         sql, usage, model = generate_farm_sql(
#             question, start, end, house_name, belajar.schema_prompt(found), rules, error)
#         for name, value in usage.items():
#             if isinstance(value, (int, float)):
#                 usage_total[name] = usage_total.get(name, 0) + value
#         if re.fullmatch(r"SELECT\s+1\s+AS\s+query_not_supported(?:\s+LIMIT\s+1)?\s*;?", sql, flags=re.IGNORECASE):
#             return {
#                 "status": "not_supported", "engine": "llm_generated_sql_validated", "model": model,
#                 "planner_usage": usage_total, "row_count": 0, "rows": [], "truncated": False,
#                 "read_only": True, "note": "Tidak ada query aman dari skema Farm. Tanyakan data yang kurang kepada pengguna.",
#             }
#         try:
#             validated_sql, fetched = run(sql)
#         except Exception as exc:
#             session.rollback()
#             if attempt == 2:
#                 raise
#             error = f"SQL: {sql[:200]} | Error: {str(exc)[:180]}"
#             continue
#         if fetched:
#             try:
#                 belajar.save_recipe(session, key, question, validated_sql, user_key)
#             except Exception:
#                 session.rollback()
#                 logger.exception("Gagal menyimpan resep query")
#         return done(validated_sql, fetched, usage_total, model, "llm_generated_sql_validated")
from __future__ import annotations

import json
import logging
import os
import re
from typing import Any

from app.services.farm.farm_ai_service import ask_farm_ai
from app.services.farm import self_learning as belajar

logger = logging.getLogger("farm_ai.text_to_sql")
ALLOWED_DOMAINS = {"ayam", "telur", "pakan", "referensi"}
ALLOWED_METRICS = {
    "produksi_telur": "telur",
    "konsumsi_pakan": "pakan",
    "populasi_kesehatan_siklus": "ayam",
    "referensi_operasional": "referensi",
}

# Stable planner prefix. The model returns a constrained query plan, never executable SQL.
# SQLAlchemy in farm_query_engine compiles this plan into parameterized SELECT statements.
FARM_SQL_PLANNER_PROMPT = r"""Kamu adalah mesin Text-to-SQL untuk database operasional Farm peternakan ayam.
Tugasmu menerjemahkan pertanyaan pengguna menjadi SATU query SQL SELECT MySQL yang dapat dieksekusi. Jangan menjawab pertanyaan. Jangan membuat JSON. Keluarkan SQL saja.

BATAS KEAMANAN WAJIB:
1. Hanya SELECT. Dilarang INSERT, UPDATE, DELETE, REPLACE, UPSERT, CREATE, ALTER, DROP, TRUNCATE, CALL, SET, USE, GRANT, LOCK, INTO OUTFILE, dan multi-statement.
2. Hanya tabel/kolom pada allowlist. Jangan menebak skema lain dan jangan mengakses database Kafe/CoffeeDay.
3. Jangan gunakan SELECT *. Pilih kolom yang dibutuhkan saja; COUNT(*) diperbolehkan.
4. Semua nilai filter teks/tanggal wajib named parameter, bukan literal. Parameter yang tersedia: :start_date, :end_date, :kandang. Jangan membuat parameter lain.
5. Untuk tabel transaksi (telurpro, ayamklr, ayamvaksin, inpayamini, inpharanakayam, ketayammkn, harga), gunakan :start_date dan :end_date. Untuk tabel tanggal masuk/snapshot (ayammini, mskanakayam, perubahandataayam), gunakan setidaknya :end_date. Jangan menulis tanggal literal.
6. Jika pertanyaan menyebut satu kandang, gunakan :kandang pada kolom Kandang setelah relasi yang benar. Jika tidak menyebut kandang, jangan batasi ke satu kandang.
7. Batasi detail maksimum 1000 baris. Histori panjang harus diagregasi di MariaDB per bulan/tahun, bukan mengambil seluruh baris mentah.
7a. Jika pertanyaan meminta perbandingan, semua kandang, atau kandang seumuran, jangan membatasi query hanya ke kandang target; data kandidat pembanding harus ikut diambil.
8. Jangan gabungkan tabel tanpa relasi yang tercantum. Jangan menghitung satu catatan vaksin/obat lebih dari sekali. Jika jalur ID menunjuk ke beberapa kandang, keluarkan sebagai ambigu/tidak terpetakan, jangan gandakan.
9. Populasi sekarang memakai JmlhSkrg terbaru dari perubahandataayam per ayam.ID, bukan JmlhAwal.
10. Telurpro.Jmlh adalah butir; Telurpro.Persen adalah persen dari database.
11. InpAyamini.JmlhMkn, InpHarAnakAyam.Makanan, dan Ayammkn.Jmlh/Jmlh1 dinyatakan kg.
12. Standar produksi telur ada di datapebanding: Week umur (minggu), Day umur (hari), Egg telur per 1 ekor, Persen persentase produksi. Butir standar = populasi x Persen / 100.
13. Standard.Day1-Day2 adalah rentang umur pakan; Makan1 dan Makan2 adalah standar pakan gram. Jangan mencampur Standard (pakan) dengan datapebanding (produksi).
14. Jika tidak ada query aman dari skema ini, keluarkan persis: SELECT 1 AS query_not_supported LIMIT 1.

ALLOWLIST TABEL DAN KOLOM:
- ayam(ID, id_mini, Kandang, Indexing, Jenisayam)
- ayammini(ID, id_kcl, Tgl, Jenis, Jmlh, Ket, JenisAyam, Kelas, PosAyamMini)
- mskanakayam(ID, TglMsk, Jmlh, Bonus, Jenis, Ket, Bibit, PosAyamKcl, Kelas, PosAyamMini, PosAyamBsr, JenisAyam)
- ayamklr(ID, Tgl, Bulan, mati, sakit, jual, ket)
- ayamvaksin(id_kcl, id_mini, id_bsr, Tgl, Vaksin, Obat, BiayaVaksin, BiayaObat, PerVaksin, KetUmum, PerObat)
- telurpro(ID, Tgl, bulan, Jmlh, Persen, Minggu)
- inpayamini(ID, Tgl, JmlhMkn, JmlhKlr, Ket, JmlhJual, Makanan2, Jmlh2)
- inpharanakayam(ID, Tgl, Mati, Jenis2, Ket, Makanan, Jmlh2)
- ketayammkn(ID_ayam, Tgl, Jenis)
- datapebanding(Week, Day, Egg, Persen) -- standar produksi telur menurut umur
- standard(No, Day1, Day2, Makan1, Makan2) -- standar pakan gram
- ayammkn(ID, Tgl, Bulan, Jmlh, Jns1, Jmlh1) -- ID ke ayam.ID; jumlah pakan dalam kg
- harga(Tgl, Harga, Ket, Jenis)
- datakandang(ID, Kandang, kapasitas)
- perubahandataayam(ID, Tgl, Bulan, JmlhAwal, JmlhSkrg, Ket, Bulan1)

RELASI YANG DIIZINKAN:
- ayam.id_mini = ayammini.ID
- ayammini.id_kcl = mskanakayam.ID
- ayamklr.ID = ayam.ID
- telurpro.ID = ayam.ID
- ayamvaksin.id_bsr = ayam.ID
- ayamvaksin.id_mini = ayammini.ID
- ayamvaksin.id_kcl = mskanakayam.ID
- inpayamini.ID = ayammini.ID
- inpharanakayam.ID = mskanakayam.ID
- ketayammkn.ID_ayam = ayam.ID
- perubahandataayam.ID = ayam.ID
- datakandang.Kandang = ayam.Kandang

PANDUAN QUERY:
- Vaksin/obat per kandang harus memetakan tiga jalur: id_bsr -> ayam.ID; id_mini -> ayammini.ID -> ayam.id_mini; id_kcl -> mskanakayam.ID -> ayammini.id_kcl -> ayam.id_mini. Pastikan satu catatan hanya dihitung sekali dan hanya bila kandangnya tunggal.
- Umur/seumuran dihitung dari Mskanakayam.TglMsk. Gunakan ayam.id_mini -> ayammini.ID -> ayammini.id_kcl -> mskanakayam.ID. Jangan menyimpulkan umur dari nomor kandang.
- Gunakan Ayammkn untuk konsumsi pakan ayam besar dan Standard untuk standar pakan. Jangan gunakan tabel di luar allowlist.
- Untuk analisis lintas tahun, gunakan YEAR(Tgl) dan MONTH(Tgl) atau fungsi agregasi setara tanpa literal string format.
- Jangan menganggap data yang tidak ada sebagai nol.

KELUARAN: tepat satu SQL SELECT MySQL. Tanpa markdown, komentar, atau penjelasan."""

# ---------------------------------------------------------------------------
# Generative Text-to-SQL: model writes SQL, SQLGlot validates it, SQLAlchemy
# executes it with bound parameters on the Farm SessionDB1 connection only.
# Fail closed when SQLGlot is not installed or a query violates the allowlist.
# ---------------------------------------------------------------------------

FARM_SQL_TABLES: dict[str, set[str]] = {
    "ayam": {"id", "id_mini", "kandang", "indexing", "jenisayam"},
    "ayammini": {"id", "id_kcl", "tgl", "jenis", "jmlh", "ket", "jenisayam", "kelas", "posayammini"},
    "mskanakayam": {"id", "tglmsk", "jmlh", "bonus", "jenis", "ket", "bibit", "posayamkcl", "kelas", "posayammini", "posayambsr", "jenisayam"},
    "ayamklr": {"id", "tgl", "bulan", "mati", "sakit", "jual", "ket"},
    "ayamvaksin": {"id_kcl", "id_mini", "id_bsr", "tgl", "vaksin", "obat", "biayavaksin", "biayaobat", "pervaksin", "ketumum", "perobat"},
    "telurpro": {"id", "tgl", "bulan", "jmlh", "persen", "minggu"},
    "inpayamini": {"id", "tgl", "jmlhmkn", "jmlhklr", "ket", "jmlhjual", "makanan2", "jmlh2"},
    "inpharanakayam": {"id", "tgl", "mati", "jenis2", "ket", "makanan", "jmlh2"},
    "ketayammkn": {"id_ayam", "tgl", "jenis"},
    "datapebanding": {"week", "day", "egg", "persen"},
    "standard": {"no", "day1", "day2", "makan1", "makan2"},
    "ayammkn": {"id", "tgl", "bulan", "jmlh", "jns1", "jmlh1"},
    "harga": {"tgl", "harga", "ket", "jenis"},
    "datakandang": {"id", "kandang", "kapasitas"},
    "perubahandataayam": {"id", "tgl", "bulan", "jmlhawal", "jmlhskrg", "ket", "bulan1"},
}

_BUILTIN_TABLES = frozenset(FARM_SQL_TABLES)
_KEY_COLUMNS = {"id", "kandang", "id_ayam", "id_mini", "id_kcl", "id_bsr"}

FARM_SQL_ALLOWED_JOIN_EDGES = {
    frozenset((("ayam", "id_mini"), ("ayammini", "id"))),
    frozenset((("ayammini", "id_kcl"), ("mskanakayam", "id"))),
    frozenset((("ayamklr", "id"), ("ayam", "id"))),
    frozenset((("telurpro", "id"), ("ayam", "id"))),
    frozenset((("ayamvaksin", "id_bsr"), ("ayam", "id"))),
    frozenset((("ayamvaksin", "id_mini"), ("ayammini", "id"))),
    frozenset((("ayamvaksin", "id_kcl"), ("mskanakayam", "id"))),
    frozenset((("inpayamini", "id"), ("ayammini", "id"))),
    frozenset((("inpharanakayam", "id"), ("mskanakayam", "id"))),
    frozenset((("ketayammkn", "id_ayam"), ("ayam", "id"))),
    frozenset((("ayammkn", "id"), ("ayam", "id"))),
    frozenset((("perubahandataayam", "id"), ("ayam", "id"))),
    frozenset((("datakandang", "kandang"), ("ayam", "kandang"))),
}

FARM_SQL_PROMPT = r"""Kamu adalah penerjemah bahasa alami ke SQL MySQL read-only untuk database Farm.
Ikuti skema, relasi, aturan satu-kandang, satuan, dan larangan pada instruksi sistem.
Buat satu SELECT paling ringkas yang menjawab pertanyaan. Pilih kolom yang dibutuhkan saja.
Gunakan alias tabel pendek yang konsisten. Tabel transaksi memakai :start_date dan :end_date; tabel snapshot/umur minimal memakai :end_date.
Gunakan :kandang jika pengguna meminta satu kandang secara khusus. Jika pertanyaan meminta perbandingan, semua kandang, atau kandang seumuran, jangan membatasi query hanya ke kandang target. Nilai filter tidak boleh ditulis literal. Untuk cek teks terisi, gunakan LENGTH(TRIM(kolom)) > 0, bukan literal string kosong.
Untuk histori lebih dari 45 hari, utamakan agregasi bulanan/tahunan di SQL.
Jangan gunakan SELECT *, CTE, UNION, fungsi buatan sendiri, atau statement selain SELECT.
Gunakan hanya relasi yang diizinkan dan batasi detail maksimum 1000 baris.
Keluarkan SQL saja, tanpa markdown, komentar, atau penjelasan."""



def _local_plan(question: str) -> dict[str, Any]:
    q = re.sub(r"\s+", " ", (question or "").lower()).strip()
    domains: set[str] = set()
    metrics: set[str] = set()
    general_knowledge = any(q.startswith(prefix) for prefix in ("apa itu ", "jelaskan ", "apa fungsi ", "apa manfaat "))
    has_operational_scope = any(term in q for term in (
        "kandang", "riwayat", "catatan", "berapa kali", "sudah diberikan", "sudah dilakukan",
        "data", "populasi", "produksi", "periode", "tanggal", "perbandingan",
    ))
    if general_knowledge and not has_operational_scope:
        return {
            "use_database": False, "domains": [], "metrics": [],
            "granularity": "summary", "reason": "Pertanyaan pengetahuan umum; tidak perlu query database Farm.",
            "planner": "local_general_knowledge",
        }
    if any(x in q for x in ("telur", "produksi", "butir", "papan", "ikat", "persen produksi")):
        domains.add("telur")
        metrics.add("produksi_telur")
    # Kata analitik/perbandingan juga pertanyaan operasional (termasuk pertanyaan lanjutan
    # singkat seperti "naik atau turun?" atau "bandingkan dengan yang lain").
    if any(x in q for x in (
        "naik", "turun", "menurun", "meningkat", "anjlok", "tren", "banding",
        "rata-rata", "rata rata", "di bawah", "dibawah", "kenapa", "mengapa",
    )) and not general_knowledge:
        domains.update({"telur", "ayam", "pakan"})
        metrics.update({"produksi_telur", "populasi_kesehatan_siklus", "konsumsi_pakan"})
    if any(x in q for x in ("pakan", "makan", "konsumsi", "feed", "gram per ekor")):
        domains.add("pakan")
        metrics.add("konsumsi_pakan")
    if any(x in q for x in ("mati", "kematian", "sakit", "jual", "populasi", "jumlah ayam", "vaksin", "obat", "umur", "seumuran", "anak ayam", "masuk bibit")):
        domains.add("ayam")
        metrics.add("populasi_kesehatan_siklus")
    if any(x in q for x in ("harga", "biaya", "kapasitas", "standar", "benchmark", "referensi")):
        domains.add("referensi")
        metrics.add("referensi_operasional")

    broad = any(x in q for x in ("analisis lengkap", "kondisi kandang", "performa kandang", "secara keseluruhan", "semua data", "analisis keseluruhan"))
    if "kandang" in q and any(x in q for x in ("analisis", "analisa", "bagaimana", "kenapa", "mengapa", "evaluasi", "kondisi", "performa")):
        broad = True
    if "per kandang" in q:
        domains.add("ayam")
        metrics.add("populasi_kesehatan_siklus")
    if any(x in q for x in ("seumuran", "sama umur", "bandingkan kandang", "perbandingan kandang")):
        domains.update({"ayam", "telur", "pakan"})
        metrics.update({"populasi_kesehatan_siklus", "produksi_telur", "konsumsi_pakan"})
    if broad:
        domains.update({"ayam", "telur", "pakan"})
        metrics.update({"populasi_kesehatan_siklus", "produksi_telur", "konsumsi_pakan"})
    if not domains:
        return {
            "use_database": False, "domains": [], "metrics": [],
            "granularity": "summary", "reason": "Pertanyaan tidak membutuhkan data operasional Farm.",
            "planner": "local_intent",
        }
    long_period = bool(re.search(r"\b(\d+)\s*(tahun|bulan)\b", q))
    return {
        "use_database": True,
        "domains": sorted(domains),
        "metrics": sorted(metrics),
        "granularity": "monthly" if long_period else "daily",
        "reason": "Domain awal dipilih secara lokal; query SQL generatif akan menentukan tabel/kolom yang diperlukan.",
        "planner": "local_intent",
    }


def plan_farm_query(question: str, *, allow_model: bool = True) -> dict[str, Any]:
    """Choose initial context domains locally; actual SQL is generated separately after confirmation."""
    plan = _local_plan(question)
    if plan.get("use_database") or not allow_model or plan.get("planner") == "local_general_knowledge":
        return plan
    q = (question or "").lower()
    farm_terms = ("kandang", "ayam", "ternak", "bibit", "produksi", "telur", "pakan", "populasi", "vaksin", "obat", "seumuran", "umur", "stok", "gudang")
    if any(term in q for term in farm_terms) or re.search(r"\b\d{1,3}[a-z]?\b", q):
        plan.update({
            "use_database": True,
            "domains": ["ayam", "pakan", "telur"],
            "metrics": ["populasi_kesehatan_siklus", "konsumsi_pakan", "produksi_telur"],
            "granularity": "daily",
            "reason": "Pertanyaan terdeteksi sebagai operasional Farm; SQL generatif akan menentukan query spesifik.",
            "planner": "local_operational_fallback",
        })
    return plan


def generate_farm_sql(question: str, start_date: str, end_date: str, selected_house: str | None = None,
                      extra_schema: str = "", rules: list[str] | None = None, error: str = "") -> tuple[str, dict[str, Any], str]:
    """Ask the configured Farm provider for a real SQL SELECT statement."""
    if not os.getenv("FARM_OPENAI_API_KEY") or not os.getenv("FARM_OPENAI_MODEL"):
        raise RuntimeError("Konfigurasi provider Farm AI belum tersedia untuk Text-to-SQL.")
    dynamic = {
        "pertanyaan": question.strip(),
        "periode": {"mulai": start_date, "sampai": end_date},
        "kandang_terpilih": selected_house,
        "instruksi_parameter": "Gunakan :start_date dan :end_date; :kandang hanya jika kandang terpilih tidak null.",
    }
    if rules:
        dynamic["aturan_dari_pengguna"] = rules
    if error:
        dynamic["perbaiki_query_gagal"] = error[:400]
    raw, usage, model = ask_farm_ai([
        {"role": "system", "content": FARM_SQL_PLANNER_PROMPT + "\n\n" + FARM_SQL_PROMPT + extra_schema},
        {"role": "user", "content": json.dumps(dynamic, ensure_ascii=False)},
    ])
    sql = (raw or "").strip()
    sql = re.sub(r"^```(?:sql)?\s*|\s*```$", "", sql, flags=re.IGNORECASE).strip()
    return sql, usage or {}, str(model or "")


def validate_farm_sql(sql: str) -> tuple[str, set[str]]:
    """Parse and validate a single read-only query. Raises on every unsafe construct."""
    if not isinstance(sql, str) or not sql.strip() or len(sql) > 12000:
        raise ValueError("SQL kosong atau terlalu panjang.")
    if "--" in sql or "/*" in sql or "*/" in sql or "#" in sql:
        raise ValueError("Komentar SQL tidak diizinkan.")
    try:
        import sqlglot
        from sqlglot import exp
    except ImportError as exc:
        raise RuntimeError("Dependensi sqlglot belum terpasang. Jalankan pip install -r farm_ai_sql_dependencies.txt.") from exc

    statements = sqlglot.parse(sql, read="mysql")
    if len(statements) != 1 or statements[0] is None:
        raise ValueError("Hanya satu statement SQL yang diizinkan.")
    tree = statements[0]
    if not isinstance(tree, exp.Select):
        raise ValueError("Hanya SELECT yang diizinkan.")
    forbidden_types = tuple(
        cls for cls in (
            getattr(exp, "Insert", None), getattr(exp, "Update", None), getattr(exp, "Delete", None),
            getattr(exp, "Create", None), getattr(exp, "Drop", None), getattr(exp, "Alter", None),
            getattr(exp, "Command", None), getattr(exp, "Into", None), getattr(exp, "Lock", None),
            getattr(exp, "Copy", None), getattr(exp, "Transaction", None), getattr(exp, "Set", None),
            getattr(exp, "Use", None), getattr(exp, "Merge", None), getattr(exp, "Union", None),
            getattr(exp, "CTE", None), 
            getattr(exp, "Offset", None),
        ) if cls is not None
    )
    if any(isinstance(node, forbidden_types) for node in tree.walk()):
        raise ValueError("Query memuat konstruksi SQL yang tidak diizinkan.")

    allowed_functions = {
        "COUNT", "SUM", "AVG", "MIN", "MAX", "COALESCE", "CAST", "YEAR", "MONTH",
        "DAY", "DATE", "ROUND", "ABS", "IF", "IFNULL", "NULLIF", "LOWER", "UPPER",
        "LENGTH", "TRIM", "CONCAT", "LEFT", "RIGHT", "STR_TO_DATE", "DATE_FORMAT",
        "DATEDIFF", "TIMESTAMPDIFF", "SUBSTRING", "REPLACE", "CEIL", "FLOOR", "WEEK", "CASE", "DATE_ADD", "DATE_SUB", "GREATEST", "LEAST",
    }
    func_base = getattr(exp, "Func", None)
    if func_base is not None:
        for function_node in tree.find_all(func_base):
            try:
                function_name = str(function_node.sql_name()).upper()
            except Exception:
                function_name = ""
            if function_name not in allowed_functions:
                raise ValueError(f"Fungsi SQL tidak diizinkan: {function_name or type(function_node).__name__}.")

    for star_node in tree.find_all(exp.Star):
        if not isinstance(star_node.parent, exp.Count):
            raise ValueError("SELECT * tidak diizinkan; COUNT(*) tetap diperbolehkan.")

    table_aliases: dict[str, str] = {}
    used_tables: set[str] = set()
    for table in tree.find_all(exp.Table):
        name = (table.name or "").lower()
        if name not in FARM_SQL_TABLES:
            raise ValueError(f"Tabel di luar allowlist: {name or '(kosong)'}.")
        if table.db or table.catalog:
            raise ValueError("Nama database/schema eksplisit tidak diizinkan.")
        alias = (table.alias_or_name or name).lower()
        if alias in table_aliases:
            raise ValueError(f"Alias tabel ganda tidak diizinkan: {alias}.")
        table_aliases[alias] = name
        used_tables.add(name)
    if not used_tables:
        raise ValueError("Query harus membaca minimal satu tabel Farm yang diizinkan.")

    for column in tree.find_all(exp.Column):
        col_name = (column.name or "").lower()
        if not col_name:
            raise ValueError("Nama kolom kosong.")
        if column.table:
            table_name = table_aliases.get(column.table.lower())
            if not table_name:
                raise ValueError(f"Alias tabel tidak dikenal: {column.table}.")
            if col_name not in FARM_SQL_TABLES[table_name]:
                raise ValueError(f"Kolom {table_name}.{col_name} tidak diizinkan.")
        else:
            candidates = [t for t in used_tables if col_name in FARM_SQL_TABLES[t]]
            if len(candidates) != 1:
                raise ValueError(f"Kolom {col_name} harus diberi alias tabel karena ambigu/tidak dikenal.")

    for join in tree.find_all(exp.Join):
        right_tables = [t for t in join.this.find_all(exp.Table)] if hasattr(join.this, "find_all") else []
        right_names = {(table.name or "").lower() for table in right_tables}
        on_expression = join.args.get("on")
        if len(right_names) != 1 or not on_expression:
            raise ValueError("JOIN harus memiliki satu tabel tujuan dan kondisi ON eksplisit.")
        equalities = list(on_expression.find_all(exp.EQ))
        if not equalities:
            raise ValueError("JOIN wajib memakai relasi kolom yang diizinkan.")

        def validate_join_node(node: Any) -> None:
            if isinstance(node, exp.And):
                validate_join_node(node.this)
                validate_join_node(node.expression)
                return
            if isinstance(node, exp.Paren):
                validate_join_node(node.this)
                return
            if not isinstance(node, exp.EQ):
                raise ValueError("ON JOIN hanya boleh berisi relasi kolom yang digabung dengan AND.")
            left_expr, right_expr = node.this, node.expression
            if not isinstance(left_expr, exp.Column) or not isinstance(right_expr, exp.Column):
                raise ValueError("Kondisi JOIN hanya boleh membandingkan kolom yang berelasi.")
            left_table = table_aliases.get((left_expr.table or "").lower())
            right_table = table_aliases.get((right_expr.table or "").lower())
            if not left_table or not right_table:
                raise ValueError("Kolom JOIN harus memakai alias tabel yang jelas.")
            edge = frozenset(((left_table, left_expr.name.lower()), (right_table, right_expr.name.lower())))
            # Tabel yang ditemukan otomatis boleh di-JOIN lewat kolom kunci.
            dynamic_edge = (
                (left_table not in _BUILTIN_TABLES or right_table not in _BUILTIN_TABLES)
                and {left_expr.name.lower(), right_expr.name.lower()} <= _KEY_COLUMNS
            )
            if edge not in FARM_SQL_ALLOWED_JOIN_EDGES and not dynamic_edge:
                raise ValueError("JOIN memuat relasi yang tidak terdaftar di database Farm.")

        validate_join_node(on_expression)

    allowed_params = {"start_date", "end_date", "kandang"}
    params = set(re.findall(r"(?<!:):([A-Za-z_][A-Za-z0-9_]*)", sql))
    if not params.issubset(allowed_params):
        raise ValueError("SQL menggunakan parameter yang tidak dikenal.")
    transaction_date_tables = used_tables.intersection({
        "telurpro", "ayamvaksin", "ayamklr", "inpayamini", "inpharanakayam",
        "ketayammkn", "harga",
    })
    snapshot_date_tables = used_tables.intersection({"perubahandataayam", "ayammini", "mskanakayam"})
    if transaction_date_tables and not {"start_date", "end_date"}.issubset(params):
        raise ValueError("Query transaksi wajib memakai parameter :start_date dan :end_date.")
    if snapshot_date_tables and "end_date" not in params:
        raise ValueError("Query umur/populasi wajib memakai parameter :end_date.")

    limit = tree.args.get("limit")
    if limit is None:
        tree.set("limit", exp.Limit(expression=exp.Literal.number(1000)))
    else:
        try:
            limit_value = int(limit.expression.this)
        except (TypeError, ValueError, AttributeError):
            raise ValueError("LIMIT harus berupa angka literal.")
        if limit_value < 1:
            raise ValueError("LIMIT harus lebih besar dari nol.")
        if limit_value > 1000:
            limit.set("expression", exp.Literal.number(1000))

    normalized = tree.sql(dialect="mysql")
    return normalized, params


def execute_generated_farm_sql(session: Any, question: str, period: dict[str, Any], selected_house: dict[str, Any] | None = None,
                             user_key: str = "") -> dict[str, Any]:
    """Generate, validate, and execute SQL using bound values on Farm's session."""
    from sqlalchemy import text
    try:
        import sqlglot  # noqa: F401 - fail before spending a provider call if validator is missing
    except ImportError as exc:
        raise RuntimeError("Dependensi sqlglot belum terpasang. Jalankan pip install -r farm_ai_sql_dependencies.txt.") from exc
    start = str(period.get("start") or period.get("mulai") or "")
    end = str(period.get("end") or period.get("sampai") or "")
    house_name = str((selected_house or {}).get("kandang") or "").strip() or None
    q = re.sub(r"\s+", " ", (question or "").lower())
    comparison_intent = any(term in q for term in (
        "seumuran", "sama umur", "banding", "perbandingan",
        "semua kandang", "seluruh kandang", "per kandang", "antar kandang",
        "kandang lain", "kandang yang lain", " vs ", "versus", "rata-rata farm", "rata rata farm",
    ))
    if comparison_intent:
        house_name = None
    found = belajar.discover_tables(session, set(_BUILTIN_TABLES))
    for name, (_, columns) in found.items():
        FARM_SQL_TABLES[name] = {column.lower() for column in columns}
    rules = belajar.load_rules(session, user_key) if user_key else []
    # Aturan pribadi ikut menjadi bagian kunci, agar resep tidak tertukar antar aturan.
    key = belajar.question_key(question, house_name, " ".join(rules))

    def run(sql: str) -> tuple[str, list[dict[str, Any]]]:
        validated_sql, names = validate_farm_sql(sql)
        values = {"start_date": start, "end_date": end, "kandang": house_name}
        if "kandang" in names and not house_name:
            raise ValueError("SQL meminta filter kandang, tetapi nama kandang belum terverifikasi.")
        result = session.execute(text(validated_sql), {name: values[name] for name in names})
        return validated_sql, [dict(row) for row in result.mappings().fetchmany(1001)]

    def done(validated_sql, fetched, usage, model, engine) -> dict[str, Any]:
        rows = fetched[:300]
        return {
            "status": "ok", "engine": engine, "model": model, "planner_usage": usage,
            "sql": validated_sql, "row_count": len(rows), "rows": rows,
            "truncated": len(fetched) > len(rows), "read_only": True,
        }

    recipe = belajar.find_recipe(session, key)
    if recipe:
        try:
            return done(*run(recipe), {}, "resep-tersimpan", "learned_recipe")
        except Exception:
            session.rollback()
            belajar.forget_recipe(session, key)

    error, usage_total = "", {}
    for attempt in (1, 2):  # percobaan kedua: model memperbaiki query yang gagal
        session.commit()
        sql, usage, model = generate_farm_sql(
            question, start, end, house_name, belajar.schema_prompt(belajar.relevant_tables(found, " ".join([question, *rules]))), rules, error)
        for name, value in usage.items():
            if isinstance(value, (int, float)):
                usage_total[name] = usage_total.get(name, 0) + value
        if re.fullmatch(r"SELECT\s+1\s+AS\s+query_not_supported(?:\s+LIMIT\s+1)?\s*;?", sql, flags=re.IGNORECASE):
            return {
                "status": "not_supported", "engine": "llm_generated_sql_validated", "model": model,
                "planner_usage": usage_total, "row_count": 0, "rows": [], "truncated": False,
                "read_only": True, "note": "Tidak ada query aman dari skema Farm. Tanyakan data yang kurang kepada pengguna.",
            }
        try:
            validated_sql, fetched = run(sql)
        except Exception as exc:
            session.rollback()
            if attempt == 2:
                raise
            error = f"SQL: {sql[:200]} | Error: {str(exc)[:180]}"
            continue
        if fetched:
            try:
                belajar.save_recipe(session, key, question, validated_sql, user_key)
            except Exception:
                session.rollback()
                logger.exception("Gagal menyimpan resep query")
        return done(validated_sql, fetched, usage_total, model, "llm_generated_sql_validated")
