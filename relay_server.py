"""
ULTRAPARKOUR — Relay (Aktarıcı) Sunucu — N-Kişilik Lobi Sürümü
==================================================================
WebSocket üzerinden çalışır (Render gibi barındırma servisleri ham TCP'yi
yönlendirmediği için).

  - Oda oluşturma (isim + isteğe bağlı şifre + mod: duello/futbol)
  - DÜELLO modu artık 2-4 KİŞİLİK bir lobi: oda kurucusu diğerlerinin
    katılmasını bekler, katılanları canlı görür, istediği an "BAŞLAT" der.
  - FUTBOL modu eskisi gibi 2 kişilik, ikinci kişi katılınca otomatik başlar.
  - Aktif odaların listesini isteme (Odaları Ara ekranı için)
  - Şifreli/şifresiz odaya katılma
  - Maç başladıktan sonra: her oyuncunun mesajı ODADAKİ DİĞER HERKESE
    aynen aktarılır (pos/atis/hit/oldu/top/topat/vb — oyunun kendi
    protokolü, sunucu içeriğe karışmaz, sadece gönderen dışında herkese iletir)

Bulutta çalıştırmak için (Render vb.):
  - Bu dosyayı ve requirements.txt'i (içinde 'websockets' satırı olmalı) yükle
  - Start Command: python relay_server.py
"""

import asyncio
import json
import os
import time
import websockets

PORT = int(os.environ.get('PORT', 5555))
PROTOKOL_SURUMU = 3  # ULTRAPARKOUR.py'deki MP_PROTOKOL_SURUMU ile eşleşmeli (N-kişilik lobi ile arttı)

MAKS_OYUNCU = {'duello': 4, 'futbol': 2}
MIN_OYUNCU_BASLAT = 2

# oda_adi -> {
#   'sifre': str,              # "" ise şifresiz
#   'mod': 'duello'|'futbol',
#   'oyuncular': [websocket, ...],   # duello'da 2-4, futbol'da 2
#   'adlar': [kullanici_adi, ...],
#   'olusturulma': zaman damgası
#   'basladi': bool,           # maç başladı mı (artık lobiye yeni katılım kabul edilmez)
#   'baslat_event': asyncio.Event(),  # kurucu 'BAŞLAT' deyince / (futbolda) 2. kişi katılınca tetiklenir
# }
odalar = {}


async def gonder(ws, veri):
    try:
        await ws.send(json.dumps(veri))
    except Exception:
        pass


async def herkese_gonder(oda, veri):
    for c in oda['oyuncular']:
        await gonder(c, veri)


async def lobi_guncelle_yayinla(oda):
    """Odadaki herkese güncel oyuncu listesini + kimin kurucu olduğunu gönderir."""
    await herkese_gonder(oda, {
        'sys': 'lobi_guncelle',
        'adlar': oda['adlar'],
        'oyuncu_sayisi': len(oda['oyuncular']),
        'maks_oyuncu': MAKS_OYUNCU.get(oda['mod'], 2),
        'min_baslat': MIN_OYUNCU_BASLAT,
        'mod': oda['mod'],
    })


async def oda_listesi_gonder(ws):
    liste = []
    for ad, oda in odalar.items():
        maks = MAKS_OYUNCU.get(oda['mod'], 2)
        if not oda['basladi'] and len(oda['oyuncular']) < maks:  # sadece boş yer olan, başlamamış odalar listelensin
            liste.append({
                'ad': ad,
                'mod': oda['mod'],
                'sifreli': bool(oda['sifre']),
                'host': oda['adlar'][0] if oda['adlar'] else '?',
                'oyuncu_sayisi': len(oda['oyuncular']),
                'maks_oyuncu': maks,
            })
    await gonder(ws, {'sys': 'oda_listesi', 'odalar': liste})


async def handler(websocket):
    oda_adi = None
    kendi_indeks = None
    try:
        async for ilk_mesaj in websocket:
            try:
                veri = json.loads(ilk_mesaj)
            except Exception:
                continue
            tip = veri.get('t')

            # --- SÜRÜM KONTROLÜ: giriş noktası mesajlarında istemcinin sürümünü doğrula ---
            if tip in ('oda_listesi_iste', 'oda_kur', 'oda_katil'):
                istemci_surumu = veri.get('surum')
                if istemci_surumu != PROTOKOL_SURUMU:
                    await gonder(websocket, {
                        'sys': 'surum_uyumsuz',
                        'sunucu_surumu': PROTOKOL_SURUMU,
                        'sizin_surumu': istemci_surumu if istemci_surumu is not None else 'bilinmiyor (çok eski sürüm)',
                    })
                    continue

            if tip == 'oda_listesi_iste':
                await oda_listesi_gonder(websocket)
                continue

            if tip == 'oda_kur':
                istenen_ad = str(veri.get('oda_adi', '')).strip()[:24]
                if not istenen_ad:
                    await gonder(websocket, {'sys': 'hata', 'mesaj': 'Oda adı boş olamaz.'})
                    continue
                if istenen_ad in odalar:
                    await gonder(websocket, {'sys': 'oda_var'})
                    continue
                mod = veri.get('mod', 'duello')
                odalar[istenen_ad] = {
                    'sifre': str(veri.get('sifre', ''))[:24],
                    'mod': mod,
                    'oyuncular': [websocket],
                    'adlar': [str(veri.get('kullanici_adi', 'Oyuncu'))[:16]],
                    'olusturulma': time.time(),
                    'basladi': False,
                    'baslat_event': asyncio.Event(),
                }
                oda_adi = istenen_ad
                kendi_indeks = 0
                await gonder(websocket, {'sys': 'bekliyor', 'kendi_indeks': 0})

                if mod == 'duello':
                    # ÖNEMLİ: Kurucu için AYRI bir bekleme (polling) döngüsü YOK — kurucu bu ana
                    # 'async for' döngüsünde kalmaya devam ediyor. Çünkü kendi göndereceği
                    # 'mac_baslat' mesajını okuyabilmesi lazım; ayrı bir bekleme döngüsüne
                    # girseydi kendi mesajını hiç okumazdı (tam bu hatayı yaşamıştık).
                    continue
                else:
                    # FUTBOL: kurucu kendisi hiçbir mesaj göndermez (sadece 2. kişiyi bekler),
                    # bu yüzden burada eskisi gibi bir bekleme (polling) döngüsü GEREKLİ —
                    # 2. kişi katılınca 'oda_katil' tarafı 'baslat_event'i tetikler.
                    while True:
                        if websocket.close_code is not None:
                            return
                        if oda_adi not in odalar:
                            return
                        if odalar[oda_adi]['baslat_event'].is_set():
                            break
                        await asyncio.sleep(0.3)
                    break

            if tip == 'oda_katil':
                istenen_ad = str(veri.get('oda_adi', '')).strip()[:24]
                oda = odalar.get(istenen_ad)
                if not oda:
                    await gonder(websocket, {'sys': 'oda_yok'})
                    continue
                if oda['basladi']:
                    await gonder(websocket, {'sys': 'doldu'})  # maç zaten başladı, artık katılınamaz
                    continue
                maks = MAKS_OYUNCU.get(oda['mod'], 2)
                if len(oda['oyuncular']) >= maks:
                    await gonder(websocket, {'sys': 'doldu'})
                    continue
                if oda['sifre'] and oda['sifre'] != str(veri.get('sifre', '')):
                    await gonder(websocket, {'sys': 'sifre_yanlis'})
                    continue

                oda['oyuncular'].append(websocket)
                oda['adlar'].append(str(veri.get('kullanici_adi', 'Oyuncu'))[:16])
                oda_adi = istenen_ad
                kendi_indeks = len(oda['oyuncular']) - 1
                await gonder(websocket, {'sys': 'katildin', 'kendi_indeks': kendi_indeks, 'mod': oda['mod']})

                if oda['mod'] == 'futbol':
                    # FUTBOL: eskisi gibi — 2. kişi katılınca anında başlar, lobi/BAŞLAT yok
                    await gonder(oda['oyuncular'][0], {'sys': 'hazir', 'host': True, 'mod': oda['mod'], 'rakip_adi': oda['adlar'][1]})
                    await gonder(oda['oyuncular'][1], {'sys': 'hazir', 'host': False, 'mod': oda['mod'], 'rakip_adi': oda['adlar'][0]})
                    oda['basladi'] = True
                    oda['baslat_event'].set()
                    break

                # DÜELLO: lobiye katıldı ama maç HENÜZ başlamadı — herkese güncel listeyi yayınla
                await lobi_guncelle_yayinla(oda)

                # Bu oyuncu da (kurucu değilse) 'baslat_event' tetiklenene kadar bekler
                while True:
                    if websocket.close_code is not None:
                        return
                    if oda_adi not in odalar:
                        return
                    if odalar[oda_adi]['baslat_event'].is_set():
                        break
                    await asyncio.sleep(0.3)
                break

            if tip == 'mac_baslat':
                oda = odalar.get(oda_adi)
                if not oda or oda['mod'] != 'duello':
                    continue
                if not oda['oyuncular'] or oda['oyuncular'][0] is not websocket:
                    continue  # sadece kurucu başlatabilir
                if len(oda['oyuncular']) < MIN_OYUNCU_BASLAT:
                    await gonder(websocket, {'sys': 'hata', 'mesaj': f'En az {MIN_OYUNCU_BASLAT} kişi gerekli.'})
                    continue
                oda['basladi'] = True
                await herkese_gonder(oda, {'sys': 'mac_basladi', 'adlar': oda['adlar']})
                oda['baslat_event'].set()
                break

        # --- Maç başladı: bundan sonra gelen her mesajı odadaki DİĞER HERKESE aynen aktar ---
        if oda_adi and oda_adi in odalar:
            async for mesaj in websocket:
                oda = odalar.get(oda_adi)
                if not oda:
                    break
                for c in oda['oyuncular']:
                    if c is not websocket:
                        try:
                            await c.send(mesaj)
                        except Exception:
                            pass

    except Exception:
        pass
    finally:
        if oda_adi and oda_adi in odalar:
            oda = odalar[oda_adi]
            if websocket in oda['oyuncular']:
                idx = oda['oyuncular'].index(websocket)
                oda['oyuncular'].remove(websocket)
                if idx < len(oda['adlar']):
                    ayrilan_ad = oda['adlar'].pop(idx)
                else:
                    ayrilan_ad = '?'
                if oda['basladi']:
                    # Maç sırasında biri ayrıldı: kalanlara haber ver
                    for c in oda['oyuncular']:
                        await gonder(c, {'sys': 'rakip_ayrildi', 'ayrilan_ad': ayrilan_ad})
                elif oda['oyuncular']:
                    # Lobi aşamasında biri ayrıldı: güncel listeyi yayınla
                    await lobi_guncelle_yayinla(oda)
            if not oda['oyuncular']:
                del odalar[oda_adi]
        try:
            await websocket.close()
        except Exception:
            pass


async def stale_oda_temizleyici():
    """Uzun süre (15 dk) lobi aşamasında takılı kalmış (maç başlamamış) odaları
    düzenli aralıklarla temizler — 'kullanılmayan sunucu' birikmesini önler."""
    while True:
        await asyncio.sleep(120)
        simdi = time.time()
        silinecekler = [ad for ad, oda in odalar.items()
                         if not oda['basladi'] and simdi - oda['olusturulma'] > 900]
        for ad in silinecekler:
            oda = odalar.get(ad)
            if oda:
                for c in oda['oyuncular']:
                    try:
                        await c.close()
                    except Exception:
                        pass
                del odalar[ad]
        if silinecekler:
            print(f"[RELAY] {len(silinecekler)} kullanılmayan oda temizlendi: {silinecekler}")


async def main():
    print(f"[RELAY] N-kişilik lobi sunucusu {PORT} portunda dinliyor...")
    asyncio.create_task(stale_oda_temizleyici())
    async with websockets.serve(handler, "0.0.0.0", PORT, ping_interval=None):
        await asyncio.Future()


if __name__ == '__main__':
    asyncio.run(main())
