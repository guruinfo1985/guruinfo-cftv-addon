#!/usr/bin/env python3
"""Guruinfo CFTV Monitor - Add-on Home Assistant para redes em CGNAT."""

import base64
import json
import os
import socket
import subprocess
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

OPTIONS_FILE = '/data/options.json'


def load_options():
    with open(OPTIONS_FILE, 'r', encoding='utf-8') as f:
        return json.load(f)


def tcp_probe(host, port, timeout=3.0):
    t0 = time.monotonic()
    try:
        with socket.create_connection((str(host).strip(), int(port)), timeout=timeout):
            return True, max(1, int((time.monotonic() - t0) * 1000))
    except Exception:
        return False, None


def build_rtsp_url(dvr, canal, subtype=1):
    host = str(dvr.get('host') or '').strip()
    port = int(dvr.get('porta_rtsp') or 554)
    user = urllib.parse.quote(str(dvr.get('usuario') or 'admin').strip(), safe='')
    pwd = urllib.parse.quote(str(dvr.get('senha') or ''), safe='')
    fab = str(dvr.get('fabricante') or 'Intelbras').lower()
    auth = f"{user}:{pwd}@" if user else ""
    if 'hik' in fab:
        ch_code = int(canal) * 100 + (2 if subtype == 1 else 1)
        return f"rtsp://{auth}{host}:{port}/Streaming/Channels/{ch_code}"
    return f"rtsp://{auth}{host}:{port}/cam/realmonitor?channel={int(canal)}&subtype={int(subtype)}"


def capture_http_snapshot_b64(dvr, canal):
    host = str(dvr.get('host') or '').strip()
    user = str(dvr.get('usuario') or 'admin').strip()
    pwd = str(dvr.get('senha') or '')
    porta_http = int(dvr.get('porta_http') or 80)
    fab = str(dvr.get('fabricante') or 'Intelbras').lower()
    if not host or not pwd:
        return None
    base = f"http://{host}:{porta_http}"
    mgr = urllib.request.HTTPPasswordMgrWithDefaultRealm()
    mgr.add_password(None, base, user, pwd)
    opener = urllib.request.build_opener(
        urllib.request.HTTPDigestAuthHandler(mgr),
        urllib.request.HTTPBasicAuthHandler(mgr),
    )
    path = f"/ISAPI/Streaming/channels/{int(canal)}02/picture" if 'hik' in fab else f"/cgi-bin/snapshot.cgi?channel={int(canal)}"
    try:
        req = urllib.request.Request(f"{base}{path}", headers={'User-Agent': 'GuruinfoCFTVMonitor/1.0'})
        with opener.open(req, timeout=3.5) as resp:
            raw = resp.read()
        if raw and len(raw) > 500 and raw[:2] == b'\xff\xd8':
            return base64.b64encode(raw).decode('ascii')
    except Exception:
        pass
    return None


def capture_snapshot_b64(dvr, canal):
    b64_http = capture_http_snapshot_b64(dvr, canal)
    if b64_http:
        return b64_http

    last_err = ''
    for subtype in (1, 0):
        rtsp_url = build_rtsp_url(dvr, canal, subtype=subtype)
        tmp_jpg = f"/tmp/snap_{canal}.jpg"
        try:
            proc = subprocess.run(
                [
                    'ffmpeg', '-y', '-rtsp_transport', 'tcp',
                    '-i', rtsp_url, '-frames:v', '1', '-q:v', '6',
                    '-vf', 'scale=480:-1', tmp_jpg,
                ],
                capture_output=True,
                timeout=7,
            )
            if proc.returncode == 0 and os.path.isfile(tmp_jpg) and os.path.getsize(tmp_jpg) > 300:
                with open(tmp_jpg, 'rb') as f:
                    return base64.b64encode(f.read()).decode('ascii')
            last_err = (proc.stderr or b'').decode('utf-8', errors='ignore').strip().splitlines()[-1:] or ['erro ffmpeg']
        except Exception as ex:
            last_err = [str(ex)]
    if int(canal) == 1 and last_err:
        print(f"[Guruinfo CFTV Monitor] Aviso snapshot {dvr.get('nome')} CAM {canal}: {last_err[0][:140]}")
    return None


def probe_hdd_http(dvr):
    host = str(dvr.get('host') or '').strip()
    user = str(dvr.get('usuario') or 'admin').strip()
    pwd = str(dvr.get('senha') or '')
    porta_http = int(dvr.get('porta_http') or 80)
    fab = str(dvr.get('fabricante') or 'Intelbras').lower()
    if not host or not pwd:
        return None

    ports_to_try = [porta_http]
    if porta_http == 80:
        ports_to_try.extend([8080, 8081])

    last_err = ''
    for p_http in ports_to_try:
        base = f"http://{host}:{p_http}"
        mgr = urllib.request.HTTPPasswordMgrWithDefaultRealm()
        mgr.add_password(None, base, user, pwd)
        opener = urllib.request.build_opener(
            urllib.request.HTTPDigestAuthHandler(mgr),
            urllib.request.HTTPBasicAuthHandler(mgr),
        )
        try:
            if 'hik' in fab:
                req = urllib.request.Request(f"{base}/ISAPI/ContentMgmt/Storage/hdd", headers={'User-Agent': 'GuruinfoCFTVMonitor/1.0'})
                with opener.open(req, timeout=3.0) as resp:
                    xml_txt = resp.read().decode('utf-8', errors='ignore')
                root = ET.fromstring(xml_txt)
                total_mb = 0.0
                free_mb = 0.0
                bad_state = False
                for hdd in root.iter():
                    if hdd.tag.endswith('hdd'):
                        cap = next((float(c.text) for c in hdd if c.tag.endswith('capacity') and c.text), 0.0)
                        fre = next((float(c.text) for c in hdd if c.tag.endswith('freeSpace') and c.text), 0.0)
                        st = next((str(c.text).lower() for c in hdd if c.tag.endswith('status') and c.text), 'ok')
                        total_mb += cap
                        free_mb += fre
                        if st not in ('ok', 'normal', 'idle', 'sleep', 'formatting'):
                            bad_state = True
                if total_mb > 0:
                    total_gb = round(total_mb / 1024.0, 1)
                    used_gb = round(max(0.0, total_mb - free_mb) / 1024.0, 1)
                    pct = min(100, max(0, int(round((used_gb / total_gb) * 100)))) if total_gb > 0 else 0
                    return {'hd_total_gb': total_gb, 'hd_usado_gb': used_gb, 'hd_pct': pct, 'hd_status': 'Erro HD' if bad_state else 'OK'}
            else:
                for cgi_path in (
                    '/cgi-bin/storageDevice.cgi?action=getDeviceAllInfo',
                    '/cgi-bin/storageDevice.cgi?action=factory.getCollect',
                ):
                    try:
                        req = urllib.request.Request(f"{base}{cgi_path}", headers={'User-Agent': 'GuruinfoCFTVMonitor/1.0'})
                        with opener.open(req, timeout=3.0) as resp:
                            txt = resp.read().decode('utf-8', errors='ignore')
                        total_b = 0.0
                        used_b = 0.0
                        states = []
                        for line in txt.splitlines():
                            if '.TotalBytes=' in line:
                                try:
                                    total_b += float(line.split('=', 1)[1].strip())
                                except Exception:
                                    pass
                            elif '.UsedBytes=' in line:
                                try:
                                    used_b += float(line.split('=', 1)[1].strip())
                                except Exception:
                                    pass
                            elif '.State=' in line:
                                states.append(line.split('=', 1)[1].strip().lower())
                        if total_b > 0:
                            gb_div = 1024.0 ** 3
                            total_gb = round(total_b / gb_div, 1)
                            used_gb = round(used_b / gb_div, 1)
                            pct = min(100, max(0, int(round((used_gb / total_gb) * 100)))) if total_gb > 0 else 0
                            bad_state = any(s in ('error', 'offline', 'noexist', 'fault') for s in states)
                            return {'hd_total_gb': total_gb, 'hd_usado_gb': used_gb, 'hd_pct': pct, 'hd_status': 'Erro HD' if bad_state else 'OK'}
                    except Exception as e2:
                        last_err = f"porta {p_http} {cgi_path}: {e2}"
        except Exception as e1:
            last_err = f"porta {p_http}: {e1}"
    if last_err:
        print(f"[Guruinfo CFTV Monitor] Aviso leitura HD {dvr.get('nome')}: {last_err[:140]}")
    return None


def main():
    print("[Guruinfo CFTV Monitor] Iniciando monitoramento em modo Host (CGNAT)...")
    probe_id = f"ha_{socket.gethostname()}"

    while True:
        interval = 30
        try:
            opts = load_options()
            server_url = str(opts.get('server_url') or 'https://suporte.guruinfo.com.br/api/cftv/ingest').strip()
            cliente = str(opts.get('cliente') or 'Guruinfo TI').strip()
            interval = max(10, int(opts.get('intervalo_segundos') or 30))
            do_snaps = bool(opts.get('capturar_snapshots', True))
            dvrs = opts.get('dvrs') or []

            results = []
            for dvr in dvrs:
                host = str(dvr.get('host') or '').strip()
                if not host:
                    continue
                porta_srv = int(dvr.get('porta_servico') or 37777)
                porta_rtsp = int(dvr.get('porta_rtsp') or 554)
                canais = int(dvr.get('canais') or 8)

                ok, lat = tcp_probe(host, porta_srv)
                if not ok:
                    ok, lat = tcp_probe(host, porta_rtsp)

                snaps = {}
                hdd_info = None
                if ok:
                    hdd_info = probe_hdd_http(dvr)
                if ok and do_snaps:
                    if not dvr.get('senha'):
                        print(f"[Guruinfo CFTV Monitor] Aviso {dvr.get('nome')}: senha vazia na configuracao do Add-on, snapshots podem falhar.")
                    for ch in range(1, min(canais, 8) + 1):
                        b64 = capture_snapshot_b64(dvr, ch)
                        if b64:
                            snaps[str(ch)] = b64
                    print(f"[Guruinfo CFTV Monitor] {dvr.get('nome')} ({host}): {len(snaps)}/{min(canais, 8)} snapshots capturados | HD: {(hdd_info or {}).get('hd_total_gb') or '-'}GB")

                results.append({
                    'id': dvr.get('id') or f"ha_{host.replace('.', '_')}",
                    'nome': dvr.get('nome') or f"DVR {host}",
                    'fabricante': dvr.get('fabricante') or 'Intelbras',
                    'modo': 'ha_addon',
                    'host': host,
                    'porta_servico': porta_srv,
                    'porta_rtsp': porta_rtsp,
                    'canais': canais,
                    'canais_online': len(snaps) if snaps else (canais if ok else 0),
                    'hd_status': (hdd_info or {}).get('hd_status') or ('OK' if ok else 'Sem sinal'),
                    'hd_total_gb': (hdd_info or {}).get('hd_total_gb'),
                    'hd_usado_gb': (hdd_info or {}).get('hd_usado_gb'),
                    'hd_pct': (hdd_info or {}).get('hd_pct'),
                    'status': 'online' if ok else 'offline',
                    'latencia_ms': lat,
                    'snapshots': snaps,
                })

            payload = json.dumps({
                'cliente': cliente,
                'probe_id': probe_id,
                'origem': 'ha_addon',
                'dvrs': results,
            }).encode('utf-8')

            req = urllib.request.Request(
                server_url,
                data=payload,
                headers={'Content-Type': 'application/json', 'User-Agent': 'GuruinfoCFTVMonitor/1.0'},
                method='POST',
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                print(f"[Guruinfo CFTV Monitor] Enviado {len(results)} DVR(s) -> HTTP {resp.status}")
        except Exception as ex:
            print(f"[Guruinfo CFTV Monitor] Aviso no ciclo: {ex}")

        time.sleep(interval)


if __name__ == '__main__':
    main()
