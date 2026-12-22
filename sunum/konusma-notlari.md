# Sunum rehberi

Süre belli olunca aşağıdan seçin. Aynı metinler `sunum.pptx` içinde konuşmacı notu olarak da var.

| Kişi | Bölüm | Slayt | Süre | Okuması gereken kod |
|---|---|---|---|---|
| **Batuhan** | Giriş, neden bu uygulama | 1-3 | 2 dk | `README.md`, `ui/mainwindow.py` |
| **Sude** | Canlı demo: veri (adım 1-4) | 4 | 3 dk | `ui/browse.py`, `core/transfer.py` |
| **İclal** | Canlı demo: SQL (adım 5-7) | 5 | 3 dk | `ui/execute.py`, `ui/plotpane.py` |
| **Ayşe** | Kod yapısı, geri alma, hız | 6-8 | 3 dk | `core/database.py`, `core/schema.py`, `ui/models.py` |
| **Cihan** | Testler, farklar, sorular | 9-11 | 2 dk | `tests/`, README "farklar" bölümü |

- **Yaklaşık 13 dakika:** tabloyu olduğu gibi uygulayın.
- **5 dakika (kişi başı 1 dk):** Batuhan slayt 2. Sude hazır veritabanıyla demo adım 3-4. İclal adım 5. Ayşe slayt 7. Cihan slayt 10. Diğer slaytları gizleyin.
- **20 dakika:** Sude indeks tasarımını, İclal JSON dışa aktarmayı ekler. Ayşe kodu ekranda açıp gösterir. Cihan testleri canlı çalıştırır.

## Demodan önce

1. Uygulamayı `DB Browser.app` ile açın ve Preferences > General > Language bölümünden Türkçe'yi seçin.
1. Sunumu yapacağınız bilgisayarda kurulumu ve demoyu en az bir kez baştan sona deneyin. Windows'ta henüz denenmedi.
2. `demo/kutuphane_yedek.db` dosyasının kopyasını alın. Canlı demoda bir şey ters giderse bunu açıp 4. adımdan devam edin.
3. Ekran kaydı alın. Projektörde okunması için Tercihler > SQL bölümünden yazı boyutunu büyütün.

## Demo, tıklama tıklama

Kısayollarda Mac'te Cmd, Windows'ta Ctrl kullanın.

**1. Tabloyu tasarla (Sude).** Yeni Veritabanı > adı `kutuphane.db`. Tasarım penceresi kendiliğinden açılır.
Tablo adı `yazar`. Ekle > `id`, AI kutusunu işaretleyin (PK da işaretlenir). Ekle > `ad`, tür TEXT, NN işaretli. Tamam.
> "Alttaki SQL biz işaretledikçe kendiliğinden yazılıyor."

**2. CSV içe aktar.** Dosya > İçe Aktar > CSV dosyasından tablo... `demo/yazar.csv` ve `demo/kitap.csv` dosyalarını birlikte seçin.
"Şu tablolar zaten var" sorusuna Evet deyin. Sonra Değişiklikleri Kaydet.
> "Ayracı ve sütun türlerini kendisi algılıyor."

**3. Değiştir, geri al.** Veriye Göz At > `kitap`. Bir başlığa çift tıklayıp değiştirin, Enter. Kaydet düğmesinin etkinleştiğini gösterin. Geri Al'a basın.
> "Kaydet demeden asıl veri değişmiyor. Nasıl olduğunu Ayşe anlatacak."

**4. Filtrele, renklendir.** `yil` sütununun filtre kutusuna `>1970` yazın.
`odunc_sayisi` başlığına sağ tık > Koşullu Biçimleri Düzenle... > Ekle > koşul `>=30` > Tamam.

**5. Sorgula (İclal).** SQL Kodunu Yürüt > SQL dosyası aç > `demo/demo.sql`. İmleci sorgunun içine koyup Shift+F5 ile tek tek çalıştırın:
- 1. sorgu: yazar başına toplam.
- 2. sorgu bilerek hatalı: `fiyat` sözcüğünün altı çizilir.
- 3. sorgu hiç bitmez: pencerenin donmadığını gösterin, sonra araç çubuğundaki kare simgeye (SQL yürütmeyi durdur) basın.

**6. Grafiğe dök.** 1. sorguyu yeniden çalıştırın. Sağ altta Grafik > `ad` için X, `odunc` için Y1. Çizgi türü Impulse.

**7. Şifrele.** Araçlar > Şifreleme Ayarla... > bir deneme parolası. Veritabanını kapatın, Son Dosyalar'dan açın, parolayı girin.

## Sorulabilecek sorular

**Geri alma nasıl çalışıyor?** Her düzenleme bir `SAVEPOINT` açar. Geri Al `ROLLBACK TO` çalıştırır, Kaydet `COMMIT` eder. (`database.py`: `begin_change`, `undo`, `save`)

**SQLite bir sütunun türünü doğrudan değiştiremez, siz nasıl yapıyorsunuz?** Yeni tanımla geçici bir tablo kurulur, veri kopyalanır, eski tablo silinir, yenisi eski adı alır. İndeks ve tetikleyiciler yeniden oluşturulur. Hata olursa hepsi geri alınır. (`database.py`: `alter_table`, `_rebuild`)

**CREATE TABLE metnini nasıl anlıyorsunuz?** Önce sözcüklere ayrılır (`sqltext.py`), sonra bir ayrıştırıcı bunu Python nesnelerine çevirir (`schema.py`).

**Uzun sorguda pencere neden donmuyor?** Sorgu ayrı bir `QThread` içinde çalışır. Durdur düğmesi SQLite'ın `interrupt` işlevini çağırır. (`execute.py`: `Runner`)

**Bir milyon satır nasıl hızlı açılıyor?** Yalnızca gereken bölümler `LIMIT/OFFSET` ile okunur. (`models.py`: `raw_row`)

**Şifrelemeyi siz mi yazdınız?** Hayır, SQLCipher kütüphanesi yapıyor. Biz onu uygulamaya bağladık.

**Neden PyQt6?** Orijinal uygulama da Qt ile yazılmış, bu yüzden aynı pencere ve panel yapısı kurulabildi.

**Orijinalin kodunu mu kopyaladınız?** Hayır. Orijinalin menü ve pencere tanımlarından özellik listesi çıkarıldı, kod sıfırdan yazıldı.

**Yapay zekâ kullandınız mı?** Dersin kuralına göre dürüstçe yanıtlayın ve hangi bölümü kimin incelediğini söyleyin.

## Not

`kitap.csv` içindeki ödünç sayıları uydurma örnek veridir.
