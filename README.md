# DB Browser for SQLite – Python klonu

[DB Browser for SQLite](https://sqlitebrowser.org) uygulamasının tamamı Python ile yazılmış masaüstü klonu.
Başka dilde kaynak dosya yoktur. Arayüz PyQt6, veritabanı erişimi SQLCipher destekli SQLite iledir.
Özgün kaynak kod kopyalanmamış, özellikleri sıfırdan yazılmıştır.

## Mac'e kurulum

Python 3.11 veya üstü gerekir ([python.org/downloads](https://www.python.org/downloads/)). Terminal'de sırayla:

```bash
git clone https://github.com/batyou0ne/python-db-browser.git
```
```bash
cd python-db-browser
```
```bash
python3 -m venv .venv
```
```bash
.venv/bin/pip install -r requirements.txt pyinstaller
```
```bash
.venv/bin/python paketle.py
```
```bash
open dist
```

Açılan klasördeki **DB Browser** uygulamasına çift tıklayın ya da onu Uygulamalar klasörüne sürükleyin.
Paketlemeden, doğrudan çalıştırmak için: `.venv/bin/python -m dbbrowser`

Windows'ta `.venv/bin/` yerine `.venv\Scripts\` yazın. Arayüz sistem dilini izler (Türkçe / İngilizce);
Tercihler > Genel bölümünden değiştirilebilir.

Komut satırı: `python -m dbbrowser [-R] [-t TABLO] [-s BETİK.sql] [-q] [-o AYAR=DEĞER] [-S AYARLAR.json] [dosya]`

### Çift tıklanan uygulama oluşturma

```bash
.venv/bin/pip install pyinstaller
```
```bash
.venv/bin/python paketle.py
```

macOS'ta `dist/DB Browser.app` ve paylaşmak için `dist/DB Browser.zip` oluşur. Windows'ta aynı komut `dist/DB Browser/DB Browser.exe` üretir
(henüz denenmedi). Paket, oluşturulduğu işletim sistemi ve işlemci türünde çalışır; Python kurulumu gerekmez.

## Özellikler

| Alan | Neler var |
|---|---|
| Dosya | Yeni, bellek içi, salt okunur, farklı kaydet, veritabanı ekle/ayır, son dosyalar, sürükle bırak |
| Değişiklikler | Kaydedilene kadar dosyaya yazılmaz; Kaydet, Geri Al (tümü), Undo (adım adım) |
| Yapı | Tablo, indeks, görünüm, tetikleyici ağacı; tablo tasarımcısı (PK, AI, UNIQUE, CHECK, FK, COLLATE, WITHOUT ROWID, STRICT); veriyi koruyarak tablo değiştirme; indeks tasarımcısı |
| Veri | Hücre düzenleme, sütun filtreleri, genel filtre, çoklu sıralama, dondurma, gizleme, rowid, görüntüleme biçimleri, koşullu biçimler, kodlama, bul/değiştir, kopyala/yapıştır, yazdırma, birden çok görüntüleyici |
| SQL | Sekmeler, renklendirme, tamamlama (takma adlar dahil), arka planda yürütme ve durdurma, hata işaretleme, parametreler, sonuçları dışa aktarma |
| Paneller | Hücre düzenleyici (metin, RTL, hex, görüntü, JSON, XML, hesaplama), SQL günlüğü, grafik, şema |
| Aktarım | CSV içe/dışa, panodan CSV, JSON dışa, SQL dökümü içe/dışa |
| Araçlar | Pragmalar, sıkıştırma, bütünlük kontrolleri, eklenti yükleme, SQLCipher şifreleme |
| Diğer | `.sqbpro` proje dosyaları, tercihler, koyu/açık tema |

Özgün uygulamada olmayan eklemeler: adım adım geri alma, SQL parametreleri için soru penceresi,
yabancı anahtardan ilgili satıra gitme, tamamlama sırasında tablo takma adlarını tanıma.

### Özgün uygulamadan farklar

- Güncelleme denetimi, buna bağlı vekil sunucu ayarı ve bağış / hata bildirme bağlantıları yok; bunlar özgün projenin kendi sunucularına bağlıdır.
- Arayüz iki dilde. Özgün uygulamada daha çok dil var.
- Hazır C eklentileri (`math`, `formats`) yerine benzer Python fonksiyonları var: `median`, `stdev`, `reverse`, `padl`...
- Bilinmeyen bir COLLATE adı sorulmadan düz karşılaştırmayla çalışır ve hata günlüğüne yazılır.
- `.sqbpro` dosyalarında veritabanı yolu, pragmalar ve SQL sekmeleri özgün yapıdadır; filtre ve biçim gibi görünüm ayarları bu klona özgü bir bölümde saklanır.

## Kod düzeni

```
dbbrowser/
  core/            Arayüzden bağımsız katman
    sqltext.py       Belirteçleme, ifade ayırma, tırnaklama
    schema.py        CREATE TABLE / INDEX ayrıştırıcısı ve modeli
    database.py      Bağlantı, savepoint tabanlı geri alma, tablo değiştirme, şifreleme
    query.py         Filtre ve sıralamadan SQL üretimi
    transfer.py      CSV, JSON, SQL aktarımı
    functions.py     Python ile yazılmış SQL fonksiyonları
    project.py       Proje dosyaları
  ui/              PyQt6 arayüzü
    mainwindow.py    Menüler, sekmeler, paneller
    browse.py        Veriye Göz At      models.py   Tablo modelleri
    execute.py       SQL Kodunu Yürüt   editors.py  SQL ve hex düzenleyici
    structure.py     Şema ağacı, pragmalar
    cellpane.py, plotpane.py, dialogs.py, preferences.py, findbar.py
    settings.py, i18n.py, tr.py, common.py
tests/             Çekirdek, arayüz ve çeviri testleri
```

## Testler

```bash
.venv/bin/python -m pytest -q
```

Arayüz testleri pencere açmadan (offscreen) çalışır.
