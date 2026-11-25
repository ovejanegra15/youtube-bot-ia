from datetime import datetime, timezone
import json
import os
import re
import subprocess
import time
import urllib.parse
from google import genai
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload
import requests

GEMINI_API_KEY = os.environ["GEMINI_API_KEY"]
YOUTUBE_TOKEN_JSON = os.environ["YOUTUBE_TOKEN_JSON"]
PEXELS_API_KEY = os.environ.get("PEXELS_API_KEY", "").strip()


def elegir_modo() -> str:
    forzado = os.environ.get("MODO_VIDEO", "").strip().lower()
    if forzado in ("short", "largo"):
        return forzado
    # Días impares -> Short (~1 min); días pares -> Vídeo (~5 min)
    dia = datetime.now(timezone.utc).day
    return "short" if dia % 2 == 1 else "largo"


def generar_guion_y_prompts(modo: str, instruccion_extra: str = ""):
    client = genai.Client(api_key=GEMINI_API_KEY)
    num_escenas = 4 if modo == "short" else 8

    guia_voz = (
        "Escribe cada 'texto_escena' con tono natural, cercano y expresivo para locución en voz alta: "
        "usa frases cortas y claras, incluye signos de apertura y cierre en preguntas ('¿... ?') y "
        "exclamaciones ('¡... !') donde corresponda para que la entonación sea variada y no monótona, "
        "y evita símbolos raros, emojis o asteriscos. "
    )

    if modo == "short":
        prompt = (
            "Crea un guion dinámico en español para un YouTube Short de aproximadamente 1 minuto "
            "(entre 130 y 155 palabras en total) sobre un dato curioso o consejo rápido que "
            "enganche desde los primeros 3 segundos. "
            f"{guia_voz}"
            f"Divide la historia en exactamente {num_escenas} escenas ordenadas cronológicamente. "
            "Para cada escena escribe un fragmento de narración ('texto_escena'), 1 o 2 palabras clave "
            "simples en inglés para buscar fotos ('busqueda_visual', por ejemplo 'human brain', "
            "'clock time', 'sleeping bed') y una descripción visual concreta en inglés ('prompt_imagen') "
            "que represente exactamente lo que se cuenta en esa escena. "
            "Responde ÚNICAMENTE con un JSON válido con las claves: "
            "'titulo', 'descripcion', 'escenas' (lista de objetos con 'texto_escena', "
            "'busqueda_visual' y 'prompt_imagen')."
        )
    else:
        prompt = (
            "Crea un guion detallado en español para un vídeo de YouTube de aproximadamente 5 minutos "
            "(entre 720 y 820 palabras en total) sobre un tema interesante, educativo o práctico, "
            "dividido claramente en introducción, desarrollo por puntos y conclusión. "
            f"{guia_voz}"
            f"Divide el guion en exactamente {num_escenas} escenas ordenadas cronológicamente. "
            "Para cada escena escribe un fragmento de narración ('texto_escena'), 1 o 2 palabras clave "
            "simples en inglés para buscar fotos ('busqueda_visual') y una descripción visual concreta "
            "en inglés ('prompt_imagen') que ilustre exactamente lo que se explica en ese momento. "
            "Responde ÚNICAMENTE con un JSON válido con las claves: "
            "'titulo', 'descripcion', 'escenas' (lista de objetos con 'texto_escena', "
            "'busqueda_visual' y 'prompt_imagen')."
        )

    if instruccion_extra:
        prompt += f" {instruccion_extra}"

    modelos_candidatos = ["gemini-3.8-flash", "gemini-3.5-flash", "gemini-3.0-flash"]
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
                print(f"Guion generado con el modelo: {modelo_actual}")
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

    escenas_limpias = []
    narracion_completa = []
    for esc in escenas[:num_escenas]:
        texto_esc = str(esc.get("texto_escena", "")).strip()
        prompt_img = str(esc.get("prompt_imagen", "")).strip()
        busqueda_vis = str(esc.get("busqueda_visual", "")).strip() or prompt_img
        if not texto_esc or not prompt_img:
            raise ValueError("Una de las escenas no tiene 'texto_escena' o 'prompt_imagen'.")
        narracion_completa.append(texto_esc)
        escenas_limpias.append(
            {
                "texto_escena": texto_esc,
                "prompt_imagen": prompt_img,
                "busqueda_visual": busqueda_vis,
            }
        )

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


def crear_imagen_respaldo(nombre_archivo: str, idx: int):
    # Crea una composición geométrica con alto contraste y formas variadas por escena
    estilos = [
        ("0x0b132b", "0x3a86ff", "0xffbe0b", "0x80:0x220:0x920:0x420"),
        ("0x1a0933", "0xff006e", "0x00f5d4", "0x140:0x520:0x800:0x360"),
        ("0x062c24", "0x06d6a0", "0xff9f1c", "0x100:0x300:0x880:0x500"),
        ("0x2b0b0e", "0xfb5607", "0x8338ec", "0x160:0x460:0x760:0x440"),
    ]
    fondo, prim, sec, caja = estilos[idx % len(estilos)]
    bx, by, bw, bh = caja.split(":")

    filtro = (
        f"color=c={fondo}:s=1080x1920:d=1,"
        f"drawbox=x=0:y=240:w=1080:h=1440:color={prim}@0.22:t=fill,"
        f"drawbox=x={bx}:y={by}:w={bw}:h={bh}:color={sec}@0.35:t=fill,"
        f"drawbox=x={bx}:y={by}:w={bw}:h={bh}:color={sec}@0.95:t=8,"
        f"drawgrid=width=180:height=180:thickness=2:color={prim}@0.25,"
        f"drawbox=x=120:y=320:w=840:h=18:color={sec}@0.9:t=fill,"
        f"drawbox=x=120:y=1580:w=840:h=18:color={prim}@0.9:t=fill"
    )
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-f",
            "lavfi",
            "-i",
            filtro,
            "-frames:v",
            "1",
            nombre_archivo,
        ],
        check=True,
    )


def validar_y_guardar_imagen(contenido: bytes, nombre_archivo: str) -> bool:
    if not contenido or len(contenido) < 8000:
        return False
    with open(nombre_archivo, "wb") as f:
        f.write(contenido)
    check = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", nombre_archivo, "-f", "null", "-"],
        capture_output=True,
        text=True,
    )
    return check.returncode == 0


def buscar_en_pexels(query: str, idx: int) -> bytes | None:
    if not PEXELS_API_KEY:
        return None
    try:
        r = requests.get(
            "https://api.pexels.com/v1/search",
            headers={"Authorization": PEXELS_API_KEY},
            params={
                "query": query[:60],
                "per_page": 6,
                "orientation": "portrait",
            },
            timeout=20,
        )
        r.raise_for_status()
        photos = r.json().get("photos", [])
        if not photos:
            return None
        foto = photos[idx % len(photos)]
        url_foto = foto.get("src", {}).get("large2x") or foto.get("src", {}).get("large")
        if not url_foto:
            return None
        img_resp = requests.get(url_foto, timeout=30)
        img_resp.raise_for_status()
        return img_resp.content
    except Exception as exc:
        print(f"Aviso Pexels escena {idx}: {exc}")
        return None


def buscar_en_wikimedia(query: str, idx: int) -> bytes | None:
    try:
        termino = urllib.parse.quote(query[:50])
        url_api = (
            f"https://commons.wikimedia.org/w/api.php?action=query&generator=search"
            f"&gsrsearch=File:{termino}&gsrnamespace=6&gsrlimit=6"
            f"&prop=imageinfo&iiprop=url&format=json"
        )
        r = requests.get(
            url_api,
            timeout=20,
            headers={"User-Agent": "YouTubeBotIA/1.0 (github-actions)"},
        )
        r.raise_for_status()
        pages = list(r.json().get("query", {}).get("pages", {}).values())
        for pagina in pages:
            infos = pagina.get("imageinfo", [])
            if infos and infos[0].get("url"):
                img_url = infos[0]["url"]
                if img_url.lower().endswith((".jpg", ".jpeg", ".png", ".webp")):
                    img_r = requests.get(
                        img_url,
                        timeout=25,
                        headers={"User-Agent": "YouTubeBotIA/1.0 (github-actions)"},
                    )
                    if img_r.ok and len(img_r.content) >= 8000:
                        return img_r.content
        return None
    except Exception as exc:
        print(f"Aviso Wikimedia escena {idx}: {exc}")
        return None


def generar_imagenes(escenas: list[dict], num_escenas: int) -> list[str]:
    rutas = []
    imagenes_reales_previas = []

    for idx, esc in enumerate(escenas[:num_escenas]):
        prompt_img = esc["prompt_imagen"]
        busqueda_vis = esc.get("busqueda_visual", prompt_img)
        nombre = f"escena_{idx}.jpg"
        guardada = False

        # 1) Pexels si hay clave configurada
        contenido_pexels = buscar_en_pexels(busqueda_vis, idx)
        if contenido_pexels and validar_y_guardar_imagen(contenido_pexels, nombre):
            print(f"Escena {idx} obtenida desde Pexels.")
            guardada = True

        # 2) Pollinations con pausa corta para evitar saturación
        if not guardada:
            time.sleep(2)
            encoded = urllib.parse.quote(f"{prompt_img}, vertical 9:16, cinematic")
            urls_candidatas = [
                f"https://image.pollinations.ai/prompt/{encoded}?width=1080&height=1920&nologo=true&seed={idx + 301}",
                f"https://pollinations.ai/p/{encoded}?width=1080&height=1920&nologo=true&seed={idx + 402}",
            ]
            for url in urls_candidatas:
                try:
                    r = requests.get(
                        url,
                        timeout=30,
                        headers={"User-Agent": "Mozilla/5.0"},
                    )
                    r.raise_for_status()
                    if "image" in r.headers.get("Content-Type", "").lower() and validar_y_guardar_imagen(
                        r.content, nombre
                    ):
                        print(f"Escena {idx} descargada desde Pollinations.")
                        guardada = True
                        break
                except Exception as exc:
                    print(f"Aviso Pollinations escena {idx}: {exc}")

        # 3) Wikimedia Commons como fuente gratuita alternativa
        if not guardada:
            contenido_wiki = buscar_en_wikimedia(busqueda_vis, idx)
            if contenido_wiki and validar_y_guardar_imagen(contenido_wiki, nombre):
                print(f"Escena {idx} obtenida desde Wikimedia Commons.")
                guardada = True

        # 4) Si ninguna fuente externa respondió y ya tenemos imágenes reales, reutiliza otra con distinto encuadre
        if not guardada and imagenes_reales_previas:
            origen_previo = imagenes_reales_previas[idx % len(imagenes_reales_previas)]
            subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-i",
                    origen_previo,
                    "-vf",
                    "hflip,eq=brightness=0.04:contrast=1.08",
                    nombre,
                ],
                check=True,
            )
            print(f"Escena {idx} creada variando imagen real previa ({origen_previo}).")
            guardada = True

        # 5) Último recurso: composición geométrica con contraste y cuadrícula
        if not guardada:
            print(f"Usando composición geométrica de respaldo para escena {idx}.")
            crear_imagen_respaldo(nombre, idx)

        if guardada and idx < 2:
            imagenes_reales_previas.append(nombre)
        elif guardada and "Pollinations" in nombre:
            imagenes_reales_previas.append(nombre)

        rutas.append(nombre)

    return rutas


def montar_video(rutas_imagenes: list[str]):
    duracion_total = obtener_duracion_audio("voz.mp3")
    duracion_escena = duracion_total / len(rutas_imagenes)
    fps = 25

    clips_intermedios = []
    for idx, img_path in enumerate(rutas_imagenes):
        clip_path = f"clip_{idx}.mp4"
        frames_escena = max(int(duracion_escena * fps), 25)
        cmd_clip = [
            "ffmpeg",
            "-y",
            "-loop",
            "1",
            "-i",
            img_path,
            "-vf",
            (
                f"scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,"
                f"zoompan=z='min(zoom+0.0005,1.12)':d={frames_escena}:s=1080x1920:fps={fps},"
                f"trim=duration={duracion_escena:.2f},setpts=PTS-STARTPTS"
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

    estilo_sub = "FontSize=18,Outline=2,Shadow=1,MarginV=80"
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
        "192k",
        "-pix_fmt",
        "yuv420p",
        "-shortest",
        "video_final.mp4",
    ]
    subprocess.run(cmd_final, check=True)
    print(f"Vídeo montado. Duración: {duracion_total / 60:.2f} minutos.")


def subir_a_youtube(titulo: str, descripcion: str, modo: str):
    titulo_final = titulo.strip()
    if modo == "short" and "#shorts" not in titulo_final.lower():
        titulo_final = f"{titulo_final[:86]} #Shorts".strip()

    token_info = json.loads(YOUTUBE_TOKEN_JSON)
    creds = Credentials.from_authorized_user_info(token_info)
    youtube = build("youtube", "v3", credentials=creds)

    body = {
        "snippet": {
            "title": titulo_final[:95],
            "description": descripcion[:4900],
            "categoryId": "22",
        },
        "status": {
            "privacyStatus": "private",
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
