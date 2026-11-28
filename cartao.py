#!/usr/bin/env python3
"""Cartão diário (Porto / Afurada): tempo, chuva, vento e marés. Gera cartao.png

Marés: tabela oficial do Instituto Hidrográfico (porto de Leixões), lida na hora a partir do
PDF publicado pelo IH. Se o PDF falhar, usa uma estimativa do modelo Open-Meteo.
"""
import io
import math
import re
import unicodedata
import datetime as dt
from zoneinfo import ZoneInfo
import requests
from PIL import Image, ImageDraw, ImageFont

# ---------- CONFIGURAR ----------
CIDADE = "Porto"
LAT, LON = 41.135, -8.626          # Afurada (tempo e vento)
MAR_LAT, MAR_LON = 41.14, -8.72    # ponto no mar ao largo (só para a estimativa de reserva)
TZ = "Europe/Lisbon"
SAIDA = "cartao.png"
ZH_OFFSET = 2.00                   # reserva: nível médio -> Zero Hidrográfico (Leixões: NM = 2,00 m)
# Tabela de Marés do Instituto Hidrográfico, Volume I (Portugal). Acrescentar o ano novo quando sair.
IH_PDFS = {
    2026: "https://loja.hidrografico.pt/ln/web/wp-content/uploads/2023/11/TabelaMare_I_2026_signed.pdf",
}
# --------------------------------

W, H = 1080, 1760
FONTES_B = ["/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"]
FONTES_R = ["/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"]


def f(size, bold=True):
    for nome in (FONTES_B if bold else FONTES_R):
        try:
            return ImageFont.truetype(nome, size)
        except OSError:
            pass
    return ImageFont.load_default(size)


def T(d, xy, t, font, fill="white", mid=False):
    if any(c.isdigit() for c in t) and ":" not in t:
        t = t.replace(".", ",")
    elif ":" in t:
        t = re.sub(r"(\d)\.(\d)m", r"\1,\2m", t)
    d.text(xy, t, font=font, fill=fill, anchor="mm" if mid else "la")


def RR(d, box, r, fill):
    d.rounded_rectangle(box, radius=r, fill=fill)


def get(url, params):
    r = requests.get(url, params=params, timeout=30)
    r.raise_for_status()
    return r.json()


# ---------- MARÉS: TABELA OFICIAL DO INSTITUTO HIDROGRÁFICO ----------
MESES = ["JANEIRO", "FEVEREIRO", "MARÇO", "ABRIL", "MAIO", "JUNHO",
         "JULHO", "AGOSTO", "SETEMBRO", "OUTUBRO", "NOVEMBRO", "DEZEMBRO"]
RE_MES = re.compile("|".join(MESES))
# linha da tabela de preia-mares/baixa-mares: horas, alturas, dia
RE_DIARIO = re.compile(
    r"((?:\d\d:\d\d\s+){2,4})"
    r"((?:(?<![\d.])\d\.\d(?!\d)\s+){2,4})"
    r"(?<![\d:.])(\d\d)(?![\d:.])")
# linha da tabela de alturas horárias: dia, (dia da semana), 24 alturas
RE_HORARIO = re.compile(
    r"(?<![\d:.])(\d\d)(?![\d:.])\s+(?:[^\s\d]\S{2,4}\s+)?"
    r"((?:(?<![\d.])\d\.\d\d(?!\d)\s+){23}(?<![\d.])\d\.\d\d(?!\d))")


def baixar(url):
    r = requests.get(url, timeout=180)
    r.raise_for_status()
    return r.content


def paginas_do_pdf(conteudo):
    from pypdf import PdfReader
    leitor = PdfReader(io.BytesIO(conteudo))
    paginas = []
    for p in leitor.pages:
        try:
            paginas.append(unicodedata.normalize("NFC", p.extract_text() or ""))
        except Exception:
            paginas.append("")
    return paginas


def ler_diario(paginas):
    """{(mes, dia): [(hh, mm, altura), ...]} para Leixões (horas em UTC)."""
    res = {}
    for pag in paginas:
        if "Leix" not in pag or not re.search(r"\d\d:\d\d", pag):
            continue
        meses = [(m.start(), MESES.index(m.group())) for m in RE_MES.finditer(pag)]
        if not meses:
            continue
        for m in RE_DIARIO.finditer(pag):
            antes = [mes for pos, mes in meses if pos < m.start()]
            if not antes:
                continue
            horas = re.findall(r"\d\d:\d\d", m.group(1))
            alts = [float(x) for x in m.group(2).split()]
            dia = int(m.group(3))
            if len(horas) != len(alts) or not 1 <= dia <= 31:
                continue
            chave = (antes[-1] + 1, dia)
            if chave not in res:
                res[chave] = [(int(h[:2]), int(h[3:]), a) for h, a in zip(horas, alts)]
    return res


def ler_horario(paginas):
    """{(mes, dia): [24 alturas]} para Leixões (hora 0..23 em UTC)."""
    res = {}
    for pag in paginas:
        if "Leix" not in pag:
            continue
        m_mes = RE_MES.search(pag)
        if not m_mes:
            continue
        mes = MESES.index(m_mes.group()) + 1
        for m in RE_HORARIO.finditer(pag):
            dia = int(m.group(1))
            vals = [float(x) for x in m.group(2).split()]
            if 1 <= dia <= 31 and len(vals) == 24 and (mes, dia) not in res:
                res[(mes, dia)] = vals
    return res


def preencher(vals):
    """Preenche valores em falta (None) com o vizinho mais próximo."""
    if all(v is None for v in vals):
        return None
    out = list(vals)
    for i, v in enumerate(out):
        if v is None:
            for k in range(1, 24):
                for j in (i - k, i + k):
                    if 0 <= j < len(out) and vals[j] is not None:
                        out[i] = vals[j]
                        break
                if out[i] is not None:
                    break
    return out


def mare_oficial(hoje):
    url = IH_PDFS.get(hoje.year)
    if not url:
        raise RuntimeError(f"Sem tabela do IH configurada para {hoje.year}")
    paginas = paginas_do_pdf(baixar(url))
    diario, horario = ler_diario(paginas), ler_horario(paginas)
    tz, utc = ZoneInfo(TZ), dt.timezone.utc

    eventos = []
    for delta in (-1, 0, 1):
        dia = hoje + dt.timedelta(days=delta)
        if dia.year != hoje.year:
            continue
        for hh, mm, alt in diario.get((dia.month, dia.day), []):
            loc = dt.datetime(dia.year, dia.month, dia.day, hh, mm, tzinfo=utc).astimezone(tz)
            if loc.date() == hoje:
                eventos.append((loc.hour + loc.minute / 60, loc.strftime("%H:%M"), alt,
                                "max" if alt >= 2.0 else "min"))
    eventos.sort()

    curva = []
    for h in range(24):
        u = dt.datetime(hoje.year, hoje.month, hoje.day, h, tzinfo=tz).astimezone(utc)
        linha = horario.get((u.month, u.day)) if u.year == hoje.year else None
        curva.append(linha[u.hour] if linha else None)
    curva = preencher(curva)

    if len(eventos) < 3 or curva is None or not all(0 <= v <= 5 for v in curva):
        raise RuntimeError("Dados da tabela do IH incompletos")
    return dict(curve=curva, events=eventos, fonte="IH")


def mare_modelo():
    """Estimativa de reserva (modelo Open-Meteo), convertida para o Zero Hidrográfico."""
    m = get("https://marine-api.open-meteo.com/v1/marine", {
        "latitude": MAR_LAT, "longitude": MAR_LON, "timezone": TZ, "forecast_days": 1,
        "hourly": "sea_level_height_msl",
    })
    curva = preencher(m["hourly"]["sea_level_height_msl"][:24])
    if not curva:
        return None
    curva = [v + ZH_OFFSET for v in curva]
    eventos = []
    for i in range(1, 23):
        if curva[i] > curva[i - 1] and curva[i] >= curva[i + 1]:
            eventos.append((i, f"{i:02d}h", curva[i], "max"))
        elif curva[i] < curva[i - 1] and curva[i] <= curva[i + 1]:
            eventos.append((i, f"{i:02d}h", curva[i], "min"))
    return dict(curve=curva, events=eventos, fonte="modelo")


# ---------- DADOS DO TEMPO ----------
CONDICOES = {
    0: ("Céu limpo", "sun"), 1: ("Pouco nublado", "partly"), 2: ("Parcialmente nublado", "partly"),
    3: ("Nublado", "cloud"), 45: ("Nevoeiro", "cloud"), 48: ("Nevoeiro", "cloud"),
    51: ("Chuvisco", "rain"), 53: ("Chuvisco", "rain"), 55: ("Chuvisco forte", "rain"),
    56: ("Chuvisco gelado", "rain"), 57: ("Chuvisco gelado", "rain"),
    61: ("Chuva fraca", "rain"), 63: ("Chuva", "rain"), 65: ("Chuva forte", "rain"),
    66: ("Chuva gelada", "rain"), 67: ("Chuva gelada", "rain"),
    71: ("Neve", "cloud"), 73: ("Neve", "cloud"), 75: ("Neve forte", "cloud"), 77: ("Neve", "cloud"),
    80: ("Aguaceiros fracos", "rain"), 81: ("Aguaceiros", "rain"), 82: ("Aguaceiros fortes", "rain"),
    85: ("Aguaceiros de neve", "cloud"), 86: ("Aguaceiros de neve", "cloud"),
    95: ("Trovoada", "storm"), 96: ("Trovoada com granizo", "storm"), 99: ("Trovoada com granizo", "storm"),
}
DIAS = ["Segunda", "Terça", "Quarta", "Quinta", "Sexta", "Sábado", "Domingo"]


def fetch():
    w = get("https://api.open-meteo.com/v1/forecast", {
        "latitude": LAT, "longitude": LON, "timezone": TZ, "forecast_days": 1,
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,sunset",
        "hourly": "precipitation,wind_speed_10m,wind_direction_10m",
    })
    agora = dt.datetime.now(ZoneInfo(TZ))
    tide = None
    try:
        tide = mare_oficial(agora.date())
    except Exception as e:
        print("Tabela do IH indisponível, a usar o modelo:", e)
        try:
            tide = mare_modelo()
        except Exception as e2:
            print("Marés indisponíveis:", e2)

    code = w["daily"]["weather_code"][0]
    cond, kind = CONDICOES.get(code, ("Tempo variável", "cloud"))
    h = w["hourly"]
    return dict(
        data=f"{DIAS[agora.weekday()]}, {agora.day:02d}/{agora.month:02d}",
        cond=cond, kind=kind,
        tmax=w["daily"]["temperature_2m_max"][0], tmin=w["daily"]["temperature_2m_min"][0],
        sunset=w["daily"]["sunset"][0][11:16],
        rain=[v or 0 for v in h["precipitation"][:24]],
        wind=[v or 0 for v in h["wind_speed_10m"][:24]],
        dir=[v or 0 for v in h["wind_direction_10m"][:24]],
        tide=tide,
    )


# ---------- DESENHO ----------
PALETA = {"sun": ((255, 190, 90), (225, 110, 70)), "partly": ((120, 190, 240), (60, 100, 190)),
          "cloud": ((150, 165, 185), (70, 85, 115)), "rain": ((110, 125, 150), (45, 60, 95)),
          "storm": ((85, 90, 125), (30, 30, 65))}


def gradient(img, top, bot):
    d = ImageDraw.Draw(img)
    for y in range(H):
        t = y / H
        d.line([(0, y), (W, y)], fill=tuple(int(top[i] + (bot[i] - top[i]) * t) for i in range(3)))


def cloud(d, cx, cy, s=1.0, col=(255, 255, 255)):
    for dx, dy, r in [(-70, 10, 55), (0, -25, 75), (75, 10, 55)]:
        d.ellipse([cx + dx*s - r*s, cy + dy*s - r*s, cx + dx*s + r*s, cy + dy*s + r*s], fill=col)
    d.rounded_rectangle([cx - 125*s, cy, cx + 130*s, cy + 65*s], radius=int(32*s), fill=col)


def sun(d, cx, cy, r=70):
    for a in range(0, 360, 30):
        x, y = math.cos(math.radians(a)), math.sin(math.radians(a))
        d.line([cx + x*(r+20), cy + y*(r+20), cx + x*(r+50), cy + y*(r+50)], fill=(255, 235, 150), width=10)
    d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(255, 225, 90))


def icon(d, kind, cx, cy):
    if kind == "sun":
        sun(d, cx, cy)
    elif kind == "partly":
        sun(d, cx - 50, cy - 40, 55); cloud(d, cx + 20, cy + 30, 0.9)
    elif kind == "cloud":
        cloud(d, cx, cy)
    else:
        cloud(d, cx, cy - 20, 1.0, (225, 230, 240))
        for x in (-70, -15, 40, 95):
            d.line([cx + x, cy + 70, cx + x - 18, cy + 120], fill=(150, 205, 255), width=9)
        if kind == "storm":
            d.polygon([(cx + 5, cy + 50), (cx - 30, cy + 115), (cx, cy + 105), (cx - 15, cy + 160),
                       (cx + 40, cy + 85), (cx + 8, cy + 92)], fill=(255, 225, 90))


def arrow(d, cx, cy, vento_de, size=40):
    th = math.radians((vento_de + 180) % 360)   # aponta para onde o vento vai
    pts = [(0, -size), (size*.55, -size*.1), (size*.2, -size*.1), (size*.2, size*.8),
           (-size*.2, size*.8), (-size*.2, -size*.1), (-size*.55, -size*.1)]
    d.polygon([(cx + x*math.cos(th) - y*math.sin(th), cy + x*math.sin(th) + y*math.cos(th)) for x, y in pts],
              fill="white")


CARD = ["N", "NE", "E", "SE", "S", "SO", "O", "NO"]
def card8(deg): return CARD[int((deg + 22.5) // 45) % 8]


def render(data, path):
    img = Image.new("RGB", (W, H)); gradient(img, *PALETA[data["kind"]])
    d = ImageDraw.Draw(img, "RGBA")
    PAINEL, CLARO = (10, 30, 70, 120), (200, 225, 255)

    T(d, (60, 60), CIDADE, f(60))
    T(d, (60, 135), data["data"] + "  ·  referência Afurada", f(30, False), (225, 232, 245))
    icon(d, data["kind"], 250, 400)
    T(d, (250, 548), data["cond"], f(36 if len(data["cond"]) < 16 else 30), "white", True)
    T(d, (790, 380), f"{data['tmax']:.0f}°", f(200), "white", True)
    T(d, (790, 510), f"mín {data['tmin']:.0f}°  ·  máx {data['tmax']:.0f}°", f(32, False), (225, 232, 245), True)

    y0, tw, gap = 610, 300, 30
    tiles = [("PÔR DO SOL", data["sunset"], ""), ("CHUVA TOTAL", f"{sum(data['rain']):.1f}", "mm"),
             ("VENTO MÁX", f"{max(data['wind']):.0f}", "km/h")]
    for i, (lab, val, unit) in enumerate(tiles):
        x = 60 + i * (tw + gap)
        RR(d, [x, y0, x + tw, y0 + 170], 30, (255, 255, 255, 38))
        T(d, (x + tw/2, y0 + 62), val, f(60), "white", True)
        if unit:
            T(d, (x + tw/2, y0 + 112), unit, f(26, False), (230, 236, 248), True)
        T(d, (x + tw/2, y0 + 146), lab, f(22), (230, 236, 248), True)

    # Chuva por hora
    py = 810
    RR(d, [60, py, W-60, py + 300], 36, PAINEL)
    T(d, (100, py + 28), "CHUVA POR HORA (mm)", f(26), (170, 210, 255))
    x0, x1, base, top = 100, W - 100, py + 235, py + 95
    bw = (x1 - x0) / 24
    mx = max(max(data["rain"]), 2.0)
    for h, v in enumerate(data["rain"]):
        bx = x0 + h * bw
        bh = (base - top) * v / mx
        if v > 0:
            RR(d, [bx + 4, base - max(bh, 6), bx + bw - 4, base], 6, (130, 200, 255, 235))
        else:
            d.rectangle([bx + 4, base - 4, bx + bw - 4, base], fill=(255, 255, 255, 50))
        if h % 3 == 0:
            T(d, (bx + bw/2, base + 30), f"{h:02d}h", f(22, False), CLARO, True)
    hm = max(range(24), key=lambda i: data["rain"][i])
    if data["rain"][hm] > 0:
        T(d, (x0 + hm*bw + bw/2, base - (base-top)*data["rain"][hm]/mx - 20), f"{data['rain'][hm]:.1f}", f(24), "white", True)

    # Vento por hora
    wy = 1130
    RR(d, [60, wy, W-60, wy + 320], 36, PAINEL)
    T(d, (100, wy + 28), "VENTO POR HORA (km/h)  ·  Afurada", f(26), (170, 210, 255))
    cols = list(range(0, 24, 3)); cw = (W - 200) / len(cols)
    for i, h in enumerate(cols):
        cx = 100 + cw * i + cw/2
        T(d, (cx, wy + 100), f"{h:02d}h", f(24, False), CLARO, True)
        arrow(d, cx, wy + 175, data["dir"][h])
        T(d, (cx, wy + 250), f"{data['wind'][h]:.0f}", f(40), "white", True)
        T(d, (cx, wy + 292), card8(data["dir"][h]), f(22, False), CLARO, True)

    # Maré
    ty = 1470
    RR(d, [60, ty, W-60, ty + 270], 36, PAINEL)
    tide = data["tide"]
    titulo = ("MARÉ  ·  Leixões (tabela do Instituto Hidrográfico)" if tide and tide["fonte"] == "IH"
              else "MARÉ  ·  estimativa do modelo (aprox.)")
    T(d, (100, ty + 28), titulo, f(26), (170, 210, 255))
    if not tide:
        T(d, (W/2, ty + 150), "Sem dados de maré hoje", f(30, False), CLARO, True)
    else:
        curva, eventos = tide["curve"], tide["events"]
        x0, x1, y0_, y1_ = 110, W - 110, ty + 105, ty + 205
        todos = curva + [e[2] for e in eventos]
        lo, hi = min(todos), max(todos); sp = (hi - lo) or 1
        px = lambda hora: x0 + (x1 - x0) * min(max(hora, 0), 23) / 23
        py_ = lambda alt: y1_ - (y1_ - y0_) * (alt - lo) / sp
        pts = [(px(i), py_(v)) for i, v in enumerate(curva)]
        d.polygon(pts + [(x1, y1_ + 25), (x0, y1_ + 25)], fill=(90, 170, 255, 90))
        d.line(pts, fill=(170, 220, 255), width=6, joint="curve")
        for hora, rotulo, alt, tipo in eventos:
            x, y = px(hora), py_(alt)
            d.ellipse([x-9, y-9, x+9, y+9], fill="white")
            xl = min(max(x, 230), W - 230)
            T(d, (xl, y - 30 if tipo == "max" else y + 28),
              ("Preia " if tipo == "max" else "Baixa ") + f"{rotulo}  {alt:.1f}m", f(22), "white", True)
    img.save(path)


if __name__ == "__main__":
    render(fetch(), SAIDA)
    print("Cartão guardado em", SAIDA)
