from datetime import datetime, timezone
import base64
import json
import os
import random
import re
import subprocess
import time
import urllib.parse
from google import genai
from google.auth.exceptions import RefreshError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload
from PIL import Image, ImageDraw, ImageFilter, ImageFont
import requests

GEMINI_API_KEY = os.environ["GEMINI_API_KEY"]
YOUTUBE_TOKEN_JSON = os.environ["YOUTUBE_TOKEN_JSON"]
YOUTUBE_CLIENT_ID = os.environ.get("YOUTUBE_CLIENT_ID", "").strip()
YOUTUBE_CLIENT_SECRET = os.environ.get("YOUTUBE_CLIENT_SECRET", "").strip()
YOUTUBE_REFRESH_TOKEN = os.environ.get("YOUTUBE_REFRESH_TOKEN", "").strip()
PEXELS_API_KEY = os.environ.get("PEXELS_API_KEY", "").strip()
PIXABAY_API_KEY = os.environ.get("PIXABAY_API_KEY", "").strip()


def elegir_modo() -> str:
    forzado = os.environ.get("MODO_VIDEO", "").strip().lower()
    if forzado in ("short", "largo"):
        return forzado
    # Días impares -> Short (~1 min); días pares -> Vídeo (~5 min)
    dia = datetime.now(timezone.utc).day
    return "short" if dia % 2 == 1 else "largo"


def obtener_modelos_texto(client: genai.Client) -> list[str]:
    candidatos = ["gemini-2.5-flash"]
    try:
        for m in client.models.list():
            nombre = (getattr(m, "name", "") or "").replace("models/", "")
            acciones = getattr(m, "supported_actions", None) or []
            if (
                nombre
                and "generateContent" in acciones
                and "flash" in nombre
                and "image" not in nombre
                and "audio" not in nombre
                and nombre not in candidatos
            ):
                candidatos.append(nombre)
    except Exception:
        pass
    return candidatos


def _a_texto_limpio(valor) -> str:
    if isinstance(valor, list):
        partes = [str(item).strip() for item in valor if str(item).strip()]
        return " ".join(partes).strip()
    if valor is None:
        return ""
    return str(valor).strip()


def generar_guion_y_prompts(modo: str, instruccion_extra: str = ""):
    client = genai.Client(api_key=GEMINI_API_KEY)
    num_escenas = 4 if modo == "short" else 8

    categorias = [
        "historia antigua y civilizaciones",
        "espacio, planetas y astronomía",
        "animales y naturaleza sorprendente",
        "psicología del día a día y hábitos",
        "inventos, ciencia y tecnología",
        "geografía y lugares insólitos del mundo",
        "gastronomía e historia de los alimentos",
        "cuerpo humano y sentidos",
        "arquitectura e ingeniería increíble",
        "océanos y profundidades marinas",
    ]
    categoria_elegida = random.choice(categorias)

    ejemplos_visuales = random.choice(
        [
            ("'volcano'", "'volcano eruption', 'lava flow', 'night sky'", "'VOLCÁN ACTIVO', 'DATO CURIOSO'"),
            ("'astronaut'", "'astronaut space', 'saturn rings', 'nebula'", "'EN EL ESPACIO', 'CIENCIA REAL'"),
            ("'chameleon'", "'chameleon eye', 'coral reef', 'deep forest'", "'NATURALEZA', 'ASÍ FUNCIONA'"),
            ("'compass'", "'antique compass', 'ancient map', 'lighthouse'", "'HISTORIA REAL', '¿LO SABÍAS?'"),
            ("'architecture'", "'gothic cathedral', 'suspension bridge', 'skyscrapers'", "'INGENIERÍA', 'EN EL MUNDO'"),
        ]
    )

    guia_voz = (
        "Escribe cada 'texto_escena' con tono natural, cercano y expresivo para locución en voz alta: "
        "usa frases cortas y claras, incluye signos de apertura y cierre en preguntas ('¿... ?') y "
        "exclamaciones ('¡... !') donde corresponda para que la entonación sea variada y no monótona, "
        "y evita símbolos raros, emojis o asteriscos. "
    )

    if modo == "short":
        prompt = (
            "Crea un guion dinámico en español para un YouTube Short de aproximadamente 1 minuto "
            f"(entre 130 y 155 palabras en total) sobre un dato curioso o consejo rápido dentro de la "
            f"temática '{categoria_elegida}', evitando temas repetidos como la miel, el café o los dedos "
            "arrugados en el agua, y que enganche desde los primeros 3 segundos. "
            f"{guia_voz}"
            f"Divide la historia en exactamente {num_escenas} escenas ordenadas cronológicamente. "
            "Incluye 'tema_visual' en inglés (1 o 2 palabras muy comunes para buscar fotos del tema general, "
            f"por ejemplo {ejemplos_visuales[0]}). "
            "Para cada escena escribe un fragmento de narración ('texto_escena'), 2 palabras clave "
            "muy visuales y fáciles de fotografiar en inglés distintas entre sí ('busqueda_visual', "
            f"por ejemplo {ejemplos_visuales[1]}), una etiqueta corta de 1 o 2 palabras en español "
            f"('etiqueta_escena', por ejemplo {ejemplos_visuales[2]}) y una "
            "descripción visual concreta en inglés ('prompt_imagen') que represente exactamente lo que "
            "se cuenta en esa escena. "
            "Responde ÚNICAMENTE con un JSON válido con las claves: "
            "'titulo', 'descripcion', 'tema_visual', 'escenas' (lista de objetos con 'texto_escena', "
            "'busqueda_visual', 'etiqueta_escena' y 'prompt_imagen')."
        )
    else:
        prompt = (
            "Crea un guion detallado en español para un vídeo de YouTube de aproximadamente 5 minutos "
            f"(entre 720 y 820 palabras en total) sobre un tema interesante, educativo o práctico dentro de la "
            f"temática '{categoria_elegida}', dividido claramente en introducción, desarrollo por puntos y conclusión. "
            f"{guia_voz}"
            f"Divide el guion en exactamente {num_escenas} escenas ordenadas cronológicamente. "
            "Incluye 'tema_visual' en inglés (1 o 2 palabras muy comunes para buscar fotos del tema general). "
            "Para cada escena escribe un fragmento de narración ('texto_escena'), 2 palabras clave "
            "muy visuales y fáciles de fotografiar en inglés distintas entre sí ('busqueda_visual'), una etiqueta "
            "corta de 1 o 2 palabras en español ('etiqueta_escena') y una descripción visual concreta en inglés "
            "('prompt_imagen') que ilustre exactamente lo que se explica en ese momento. "
            "Responde ÚNICAMENTE con un JSON válido con las claves: "
            "'titulo', 'descripcion', 'tema_visual', 'escenas' (lista de objetos con 'texto_escena', "
            "'busqueda_visual', 'etiqueta_escena' y 'prompt_imagen')."
        )

    if instruccion_extra:
        prompt += f" {instruccion_extra}"

    modelos_candidatos = obtener_modelos_texto(client)
    resp = None
    ultimo_error = None

    for modelo_actual in modelos_candidatos:
        for intento in range(3):
            try:
                resp = client.models.generate_content(
                    model=modelo_actual,
                    contents=prompt,
                    config={"response_mime_type": "application/json"},
                )
                print(f"Guion generado con el modelo: {modelo_actual} (Categoría: {categoria_elegida})")
                break
            except Exception as exc:
                ultimo_error = exc
                mensaje = str(exc)
                if "404" in mensaje or "NOT_FOUND" in mensaje:
                    break
                if intento < 2:
                    time.sleep(5 * (intento + 1))
        if resp is not None:
            break

    if resp is None:
        raise RuntimeError(f"No se pudo generar el guion con Gemini: {ultimo_error}")

    data = json.loads(resp.text)
    escenas = data.get("escenas", [])
    if not isinstance(escenas, list) or len(escenas) < num_escenas:
        raise ValueError("Gemini no devolvió suficientes escenas en 'escenas'.")

    tema_visual = _a_texto_limpio(data.get("tema_visual", ""))
    escenas_limpias = []
    narracion_completa = []
    for idx, esc in enumerate(escenas[:num_escenas]):
        texto_esc = _a_texto_limpio(esc.get("texto_escena", ""))
        prompt_img = _a_texto_limpio(esc.get("prompt_imagen", ""))
        busqueda_vis = _a_texto_limpio(esc.get("busqueda_visual", "")) or tema_visual or prompt_img
        etiqueta_esc = _a_texto_limpio(esc.get("etiqueta_escena", "")) or f"ESCENA {idx + 1}"
        if not texto_esc or not prompt_img:
            raise ValueError("Una de las escenas no tiene 'texto_escena' o 'prompt_imagen'.")
        narracion_completa.append(texto_esc)
        escenas_limpias.append(
            {
                "texto_escena": texto_esc,
                "prompt_imagen": prompt_img,
                "busqueda_visual": busqueda_vis,
                "tema_visual": tema_visual or busqueda_vis,
                "etiqueta_escena": etiqueta_esc,
            }
        )

    data["titulo"] = _a_texto_limpio(data.get("titulo", "")) or "Dato curioso"
    data["descripcion"] = _a_texto_limpio(data.get("descripcion", ""))
    data["narracion"] = " ".join(narracion_completa)
    data["escenas"] = escenas_limpias
    data["prompts_imagen"] = [e["prompt_imagen"] for e in escenas_limpias]
    return data, num_escenas


def preparar_texto_expresivo(texto: str) -> str:
    limpio = re.sub(r"[*_`#]+", "", texto)
    limpio = re.sub(r"\s+", " ", limpio).strip()
    return limpio


def generar_audio_y_subtitulos(texto: str, modo: str = "short"):
    texto_locucion = preparar_texto_expresivo(texto)
    rate = "+4%" if modo == "short" else "+0%"
    subprocess.run(
        [
            "edge-tts",
            "--voice",
            "es-ES-AlvaroNeural",
            "--rate",
            rate,
            "--text",
            texto_locucion,
            "--write-media",
            "voz.mp3",
            "--write-sub",
            "subtitulos.srt",
        ],
        check=True,
    )


def obtener_duracion_audio(archivo_audio: str = "voz.mp3") -> float:
    resultado = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            archivo_audio,
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return float(resultado.stdout.strip())


def cargar_fuente_pil(tamano: int):
    candidatas = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    ]
    for ruta in candidatas:
        if os.path.exists(ruta):
            return ImageFont.truetype(ruta, tamano)
    return ImageFont.load_default()


def crear_fondo_tematico(nombre_archivo: str, etiqueta_escena: str, idx: int):
    paletas = [
        ((15, 23, 42), (37, 99, 235), (245, 158, 11)),
        ((30, 27, 75), (147, 51, 234), (56, 189, 248)),
        ((6, 44, 36), (5, 150, 105), (251, 191, 36)),
        ((43, 16, 24), (225, 29, 72), (52, 211, 153)),
    ]
    base_rgb, acento1_rgb, acento2_rgb = paletas[idx % len(paletas)]
    lienzo = Image.new("RGB", (1080, 1920), base_rgb)
    capa = Image.new("RGBA", (1080, 1920), (0, 0, 0, 0))
    draw = ImageDraw.Draw(capa)

    draw.rectangle([0, 220, 1080, 1700], fill=(*acento1_rgb, 60))
    draw.ellipse([-160, 180, 560, 900], fill=(*acento2_rgb, 50))
    draw.ellipse([540, 1000, 1260, 1720], fill=(*acento1_rgb, 80))

    draw.rounded_rectangle(
        [140, 420, 940, 620],
        radius=32,
        fill=(10, 15, 30, 170),
        outline=(*acento2_rgb, 230),
        width=5,
    )

    etiqueta = re.sub(r"\s+", " ", etiqueta_escena).strip().upper()[:24]
    fuente_etiqueta = cargar_fuente_pil(64)
    bbox_etq = draw.textbbox((0, 0), etiqueta, font=fuente_etiqueta)
    ancho_etq = bbox_etq[2] - bbox_etq[0]
    alto_etq = bbox_etq[3] - bbox_etq[1]
    x_etq = (1080 - ancho_etq) // 2
    y_etq = 520 - alto_etq // 2

    draw.text((x_etq + 4, y_etq + 4), etiqueta, font=fuente_etiqueta, fill=(0, 0, 0, 210))
    draw.text((x_etq, y_etq), etiqueta, font=fuente_etiqueta, fill=(255, 255, 255, 255))

    capa_suave = capa.filter(ImageFilter.GaussianBlur(radius=1.0))
    resultado = Image.alpha_composite(lienzo.convert("RGBA"), capa_suave).convert("RGB")
    resultado.save(nombre_archivo, format="JPEG", quality=92)


def validar_y_guardar_imagen(contenido: bytes, nombre_archivo: str) -> bool:
    if not contenido or len(contenido) < 6000:
        return False
    with open(nombre_archivo, "wb") as f:
        f.write(contenido)
    check = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", nombre_archivo, "-f", "null", "-"],
        capture_output=True,
        text=True,
    )
    return check.returncode == 0


def buscar_en_pexels(query: str, idx: int, urls_usadas: set[str]) -> bytes | None:
    if not PEXELS_API_KEY:
        return None
    try:
        r = requests.get(
            "https://api.pexels.com/v1/search",
            params={
                "query": query[:60],
                "per_page": 25,
                "page": random.randint(1, 2),
                "orientation": "portrait",
            },
            headers={"Authorization": PEXELS_API_KEY, "User-Agent": "YouTubeBotIA/1.0"},
            timeout=20,
        )
        r.raise_for_status()
        fotos = r.json().get("photos", [])
        random.shuffle(fotos)
        for foto in fotos:
            src = foto.get("src", {})
            img_url = src.get("large2x") or src.get("large") or src.get("original")
            if img_url and img_url not in urls_usadas:
                img_r = requests.get(img_url, timeout=25)
                if img_r.ok and len(img_r.content) >= 8000:
                    urls_usadas.add(img_url)
                    return img_r.content
        return None
    except Exception as exc:
        print(f"[WARN] Pexels escena {idx} ({query}): {exc}")
        return None


def buscar_en_pixabay(query: str, idx: int, urls_usadas: set[str]) -> bytes | None:
    if not PIXABAY_API_KEY:
        return None
    try:
        r = requests.get(
            "https://pixabay.com/api/",
            params={
                "key": PIXABAY_API_KEY,
                "q": query[:60],
                "image_type": "photo",
                "orientation": "vertical",
                "safesearch": "true",
                "per_page": 25,
                "page": random.randint(1, 2),
            },
            timeout=20,
        )
        r.raise_for_status()
        hits = r.json().get("hits", [])
        random.shuffle(hits)
        for hit in hits:
            img_url = hit.get("largeImageURL") or hit.get("webformatURL")
            if img_url and img_url not in urls_usadas:
                img_r = requests.get(img_url, timeout=25)
                if img_r.ok and len(img_r.content) >= 8000:
                    urls_usadas.add(img_url)
                    return img_r.content
        return None
    except Exception as exc:
        print(f"[WARN] Pixabay escena {idx} ({query}): {exc}")
        return None


def buscar_en_openverse(query: str, idx: int, urls_usadas: set[str]) -> bytes | None:
    try:
        r = requests.get(
            "https://api.openverse.org/v1/images/",
            params={
                "q": query[:50],
                "page_size": 20,
                "page": random.randint(1, 2),
            },
            headers={"User-Agent": "YouTubeBotIA/1.0"},
            timeout=20,
        )
        r.raise_for_status()
        resultados = r.json().get("results", [])
        random.shuffle(resultados)
        for item in resultados:
            img_url = item.get("url")
            if img_url and img_url not in urls_usadas:
                try:
                    img_r = requests.get(
                        img_url,
                        timeout=20,
                        headers={"User-Agent": "YouTubeBotIA/1.0"},
                    )
                    if (
                        img_r.ok
                        and "image" in img_r.headers.get("Content-Type", "").lower()
                        and len(img_r.content) >= 8000
                    ):
                        urls_usadas.add(img_url)
                        return img_r.content
                except Exception:
                    continue
        return None
    except Exception as exc:
        print(f"[WARN] Openverse escena {idx} ({query}): {exc}")
        return None


def buscar_en_wikimedia(query: str, idx: int, urls_usadas: set[str]) -> bytes | None:
    try:
        termino = urllib.parse.quote(query[:45])
        url_api = (
            f"https://commons.wikimedia.org/w/api.php?action=query&generator=search"
            f"&gsrsearch=filetype:bitmap+{termino}&gsrnamespace=6&gsrlimit=20"
            f"&prop=imageinfo&iiprop=url&iiurlwidth=1280&format=json"
        )
        r = requests.get(
            url_api,
            timeout=20,
            headers={"User-Agent": "YouTubeBotIA/1.0 (github-actions)"},
        )
        r.raise_for_status()
        pages = list(r.json().get("query", {}).get("pages", {}).values())
        random.shuffle(pages)
        for pagina in pages:
            infos = pagina.get("imageinfo", [])
            if infos:
                img_url = infos[0].get("thumburl") or infos[0].get("url")
                if (
                    img_url
                    and img_url not in urls_usadas
                    and img_url.lower().endswith((".jpg", ".jpeg", ".png", ".webp"))
                ):
                    try:
                        img_r = requests.get(
                            img_url,
                            timeout=20,
                            headers={"User-Agent": "YouTubeBotIA/1.0 (github-actions)"},
                        )
                        if img_r.ok and len(img_r.content) >= 8000:
                            urls_usadas.add(img_url)
                            return img_r.content
                    except Exception:
                        continue
        return None
    except Exception as exc:
        print(f"[WARN] Wikimedia escena {idx} ({query}): {exc}")
        return None


def buscar_foto_en_bancos(query: str, idx: int, nombre: str, urls_usadas: set[str]) -> str | None:
    fuentes = [
        ("Pexels", buscar_en_pexels),
        ("Pixabay", buscar_en_pixabay),
        ("Openverse", buscar_en_openverse),
        ("Wikimedia Commons", buscar_en_wikimedia),
    ]
    for nombre_fuente, fn_busqueda in fuentes:
        contenido = fn_busqueda(query, idx, urls_usadas)
        if contenido and validar_y_guardar_imagen(contenido, nombre):
            return nombre_fuente
    return None


def generar_imagen_con_gemini(client: genai.Client, prompt_img: str, idx: int, nombre_archivo: str) -> bool:
    modelos_imagen = ["gemini-2.5-flash-image"]
    prompt_visual = (
        f"Generate a vertical 9:16 photo or illustration without any text or watermarks: {prompt_img}, "
        "cinematic lighting, high detail."
    )

    for modelo_img in modelos_imagen:
        try:
            resp = client.models.generate_content(
                model=modelo_img,
                contents=prompt_visual,
                config={"response_modalities": ["IMAGE"]},
            )
            candidatos = getattr(resp, "candidates", None) or []
            for cand in candidatos:
                contenido = getattr(cand, "content", None)
                partes = getattr(contenido, "parts", None) or []
                for parte in partes:
                    inline_data = getattr(parte, "inline_data", None)
                    if inline_data and getattr(inline_data, "data", None):
                        datos = inline_data.data
                        if isinstance(datos, str):
                            datos = base64.b64decode(datos)
                        if validar_y_guardar_imagen(datos, nombre_archivo):
                            print(f"[OK] Escena {idx} generada con {modelo_img}.")
                            return True
        except Exception as exc:
            print(f"[INFO] Gemini imagen no disponible en escena {idx} ({modelo_img}): {str(exc)[:120]}")
    return False


def generar_imagenes(escenas: list[dict], num_escenas: int) -> list[str]:
    client = genai.Client(api_key=GEMINI_API_KEY)
    rutas = []
    urls_usadas: set[str] = set()

    for idx, esc in enumerate(escenas[:num_escenas]):
        prompt_img = esc["prompt_imagen"]
        busqueda_vis = esc.get("busqueda_visual", prompt_img)
        tema_vis = esc.get("tema_visual", busqueda_vis)
        etiqueta_esc = esc.get("etiqueta_escena", f"ESCENA {idx + 1}")
        nombre = f"escena_{idx}.jpg"
        guardada = False

        # 1) Buscar foto específica de la escena
        fuente = buscar_foto_en_bancos(busqueda_vis, idx, nombre, urls_usadas)
        if fuente:
            print(f"[OK] Escena {idx} obtenida desde {fuente} ('{busqueda_vis}').")
            guardada = True

        # 2) Si no hubo suerte, buscar por tema general del vídeo
        if not guardada and tema_vis.lower() != busqueda_vis.lower():
            fuente = buscar_foto_en_bancos(tema_vis, idx + 3, nombre, urls_usadas)
            if fuente:
                print(f"[OK] Escena {idx} obtenida desde {fuente} por tema general ('{tema_vis}').")
                guardada = True

        # 3) Intentar generar imagen con Gemini (si tienes cuota habilitada)
        if not guardada and generar_imagen_con_gemini(client, prompt_img, idx, nombre):
            guardada = True

        # 4) Respaldo visual limpio (solo insignia superior, sin texto que tape subtítulos)
        if not guardada:
            print(f"[FALLBACK] Generando fondo limpio para escena {idx} ({etiqueta_esc}).")
            crear_fondo_tematico(nombre, etiqueta_esc, idx)

        rutas.append(nombre)
        if idx < num_escenas - 1:
            time.sleep(1)

    return rutas


def montar_video(rutas_imagenes: list[str]):
    duracion_total = obtener_duracion_audio("voz.mp3")
    duracion_escena = duracion_total / len(rutas_imagenes)
    fps = 25

    clips_intermedios = []
    for idx, img_path in enumerate(rutas_imagenes):
        clip_path = f"clip_{idx}.mp4"
        frames_escena = max(int(duracion_escena * fps), 25)
        if idx % 2 == 0:
            filtro_zoom = f"zoompan=z='min(zoom+0.0006,1.14)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames_escena}:s=1080x1920:fps={fps}"
        else:
            filtro_zoom = f"zoompan=z='1.12-0.0004*on':x='iw*0.15*(1-on/{frames_escena})':y='ih*0.15*(on/{frames_escena})':d={frames_escena}:s=1080x1920:fps={fps}"

        cmd_clip = [
            "ffmpeg",
            "-y",
            "-loop",
            "1",
            "-i",
            img_path,
            "-vf",
            (
                f"scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,setsar=1,"
                f"{filtro_zoom},setsar=1,"
                f"trim=duration={duracion_escena:.6f},setpts=PTS-STARTPTS"
            ),
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            clip_path,
        ]
        subprocess.run(cmd_clip, check=True)
        clips_intermedios.append(clip_path)

    with open("lista_clips.txt", "w", encoding="utf-8") as f:
        for clip in clips_intermedios:
            f.write(f"file '{clip}'\n")

    estilo_sub = "FontSize=15,Outline=2,Shadow=1,MarginV=110"
    cmd_final = [
        "ffmpeg",
        "-y",
        "-f",
        "concat",
        "-safe",
        "0",
        "-i",
        "lista_clips.txt",
        "-i",
        "voz.mp3",
        "-vf",
        f"subtitles=subtitulos.srt:force_style='{estilo_sub}'",
        "-c:v",
        "libx264",
        "-c:a",
        "aac",
        "-b:a",
        "128k",
        "-pix_fmt",
        "yuv420p",
        "-shortest",
        "video_final.mp4",
    ]
    subprocess.run(cmd_final, check=True)
    print(f"Vídeo montado. Duración: {duracion_total / 60:.2f} minutos.")


def obtener_credenciales_youtube() -> Credentials:
    try:
        token_info = json.loads(YOUTUBE_TOKEN_JSON)
    except json.JSONDecodeError as exc:
        raise RuntimeError(
            "El secreto YOUTUBE_TOKEN_JSON no contiene un JSON válido."
        ) from exc

    if not isinstance(token_info, dict):
        raise RuntimeError("YOUTUBE_TOKEN_JSON debe ser un objeto JSON.")

    token_info.setdefault("token_uri", "https://oauth2.googleapis.com/token")

    if YOUTUBE_CLIENT_ID and not token_info.get("client_id"):
        token_info["client_id"] = YOUTUBE_CLIENT_ID
    if YOUTUBE_CLIENT_SECRET and not token_info.get("client_secret"):
        token_info["client_secret"] = YOUTUBE_CLIENT_SECRET
    if YOUTUBE_REFRESH_TOKEN and not token_info.get("refresh_token"):
        token_info["refresh_token"] = YOUTUBE_REFRESH_TOKEN

    scopes = ["https://www.googleapis.com/auth/youtube.upload"]
    creds = Credentials.from_authorized_user_info(token_info, scopes=scopes)

    if not creds.valid:
        if creds.refresh_token:
            try:
                creds.refresh(Request())
            except RefreshError as exc:
                raise RuntimeError(
                    f"Error al refrescar el token de YouTube ({exc}). "
                    "El refresh_token probablemente caducó o fue revocado: "
                    "publica la app en Producción en Google Cloud Console, genera un "
                    "nuevo token OAuth con access_type='offline' y actualiza "
                    "YOUTUBE_TOKEN_JSON en GitHub."
                ) from exc
        else:
            raise RuntimeError(
                "Las credenciales de YouTube no son válidas y no incluyen 'refresh_token'. "
                "Genera un token nuevo con access_type='offline' y actualiza YOUTUBE_TOKEN_JSON."
            )

    return creds


def subir_a_youtube(titulo: str, descripcion: str, modo: str):
    titulo_final = titulo.strip()
    if modo == "short" and "#shorts" not in titulo_final.lower():
        titulo_final = f"{titulo_final[:86]} #Shorts".strip()

    creds = obtener_credenciales_youtube()
    youtube = build("youtube", "v3", credentials=creds)

    body = {
        "snippet": {
            "title": titulo_final[:95],
            "description": descripcion[:4900],
            "categoryId": "22",
        },
        "status": {
            "privacyStatus": "public",
            "selfDeclaredMadeForKids": False,
        },
    }

    media = MediaFileUpload(
        "video_final.mp4", chunksize=-1, resumable=True, mimetype="video/mp4"
    )
    request = youtube.videos().insert(
        part="snippet,status", body=body, media_body=media
    )
    response = request.execute()
    print(f"[{modo.upper()}] Vídeo subido con ID:", response.get("id"))


if __name__ == "__main__":
    modo = elegir_modo()
    print(f"Modo seleccionado: {modo}")

    data, num_escenas = generar_guion_y_prompts(modo)
    generar_audio_y_subtitulos(data["narracion"], modo)

    if modo == "largo" and obtener_duracion_audio("voz.mp3") < 270:
        data, num_escenas = generar_guion_y_prompts(
            modo,
            "Amplía bastante más el desarrollo y los ejemplos para que la narración supere las 750 palabras.",
        )
        generar_audio_y_subtitulos(data["narracion"], modo)

    imagenes = generar_imagenes(data["escenas"], num_escenas)
    montar_video(imagenes)
    subir_a_youtube(data["titulo"], data["descripcion"], modo)
