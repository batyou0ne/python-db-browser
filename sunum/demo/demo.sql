-- 1) Yazar başına kitap ve ödünç sayısı
SELECT y.ad, count(*) AS kitap, sum(k.odunc_sayisi) AS odunc
FROM kitap k JOIN yazar y ON y.id = k.yazar_id
GROUP BY y.id
ORDER BY odunc DESC;

-- 2) Bilerek hatalı: hatalı sözcüğün altı kırmızı çizilir
SELECT baslik, fiyat FROM kitap;

-- 3) Hiç bitmeyen sorgu: Durdur düğmesini göstermek için
WITH RECURSIVE sayac(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM sayac)
SELECT count(*) FROM sayac;
