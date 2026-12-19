# Farm AI — relasi dan satuan yang disetujui pengguna

## Relasi ID
- `Ayammini.IDKcl` (kolom DB `idkcl`) -> `Mskanakayam.ID`.
- `Ayam.ID_Mini` (kolom DB `idayammini`) -> `Ayammini.ID`.
- `Ayam.ID_Kcl` (kolom DB `idayamkcl`) -> `Mskanakayam.ID`.
- `Telurpro.ID` -> `Ayam.ID`; `Telurpro.Persen` adalah persentase produksi yang sudah tersimpan.
- `Ayamvaksin.ID_Kcl` (DB `idkcl`) -> `Mskanakayam.ID`; `ID_Mini` (DB `idmini`) -> `Ayammini.ID`; `ID_Bsr` (DB `id_bsr`) -> `Ayam.ID`.
- `Ayamklr.ID` -> `Ayam.ID`; `mati`, `sakit`, `jual` dipisahkan.
- `InpAyammini.ID` -> `Ayammini.ID`; `JmlhMkn` kg, `JmlhJual` jumlah dijual, `JmlhKlr` jumlah mati.
- `InpHarAnakAyam.ID` -> `Mskanakayam.ID`; `Makanan` kg dan `Mati` jumlah mati.
- `KetAyamMkn.ID_ayam` -> `Ayam.ID`; `Tgl` tanggal dan `Jenis` kode/jenis pakan.
- `Ayammkn.ID` -> `Ayam.ID`; `Jmlh` kg pakan utama; `Jns1` + `Jmlh1` jenis dan jumlah pakan kedua.

## Standar
- `StandartPro.Day1-Day2` rentang umur sejak `Mskanakayam.TglMsk`; `Pro1` target produksi telur persen. `Pro2` tidak digunakan.
- `Standard.Day1-Day2` rentang umur; `Makan1` dan `Makan2` standar pakan gram. Jangan menyamakan dengan `StandartPro`.

## Telur
- `Telurpro.Jmlh` dalam butir; `Telurpro.Persen` dibaca langsung.
- 30 butir = 1 papan; 300 butir = 1 ikat; 10 papan = 1 ikat.
- Jangan menghitung ulang `Persen` dari jumlah butir kecuali pengguna secara khusus meminta hitung ulang dan data populasi valid.

## Larangan
- Jangan mengarang relasi, angka, atau data yang tidak tersedia.
- Data kosong bukan otomatis nol.
- SQL hanya SELECT dan hanya tabel Farm yang diizinkan.
