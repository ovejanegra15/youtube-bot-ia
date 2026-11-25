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
            "simples en inglés ('busqueda_visual') y una descripción visual concreta en inglés "
            "('prompt_imagen') que represente exactamente lo que se cuenta en esa escena. "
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
            "simples en inglés ('busqueda_visual') y una descripción visual concreta en inglés "
            "('prompt_imagen') que ilustre exactamente lo que se explica en ese momento. "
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
    # Composición visual distinta en cada escena si falla la generación de imagen
    estilos = [
        ("0x0b132b", "0x3a86ff", "0xffbe0b", 110, 280, 860, 420),
        ("0x1a0933", "0xff006e", "0x00f5d4", 150, 760, 780, 380),
        ("0x062c24", "0x06d6a0", "0xff9f1c", 120, 420, 840, 520),
        ("0x2b0b0e", "0xfb5607", "0x8338ec", 170, 920, 740, 400),
    ]
    fondo, prim, sec, bx, by, bw, bh = estilos[idx % len(estilos)]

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
    if not contenido or len(contenido) < 4000:
        return False
    with open(nombre_archivo, "wb") as f:
        f.write(contenido)
    check = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", nombre_archivo, "-f", "null", "-"],
        capture_output=True,
        text=True,
    )
    return check.returncode == 0


def generar_imagen_con_gemini(client: genai.Client, prompt_img: str, idx: int, nombre_archivo: str) -> bool:
    modelos_imagen = [
        "gemini-2.5-flash-image",
        "gemini-3.1-flash-image-preview",
        "gemini-3-pro-image-preview",
    ]
    prompt_visual = (
        f"Create a vertical 9:16 illustration without any text or letters: {prompt_img}, "
        "cinematic lighting, high detail, clear focal subject."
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
                            import base64
                            datos = base64.b64decode(datos)
                        if validar_y_guardar_imagen(datos, nombre_archivo):
                            print(f"Escena {idx} generada con {modelo_img}.")
                            return True
        except Exception as exc:
            print(f"Aviso imagen Gemini ({modelo_img}) escena {idx}: {exc}")
    return False


def buscar_en_wikimedia(query: str) -> bytes | None:
    try:
        termino = urllib.parse.quote(query[:40])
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
        print(f"Aviso Wikimedia: {exc}")
        return None


def generar_imagenes(escenas: list[dict], num_escenas: int) -> list[str]:
    client = genai.Client(api_key=GEMINI_API_KEY)
    rutas = []

    for idx, esc in enumerate(escenas[:num_escenas]):
        prompt_img = esc["prompt_imagen"]
        busqueda_vis = esc.get("busqueda_visual", prompt_img)
        nombre = f"escena_{idx}.jpg"
        guardada = False

        # 1) Intentar generar la imagen de la escena con Gemini
        if generar_imagen_con_gemini(client, prompt_img, idx, nombre):
            guardada = True

        # 2) Respaldo externo en Wikimedia Commons
        if not guardada:
            contenido_wiki = buscar_en_wikimedia(busqueda_vis)
            if contenido_wiki and validar_y_guardar_imagen(contenido_wiki, nombre):
                print(f"Escena {idx} obtenida desde Wikimedia Commons.")
                guardada = True

        # 3) Respaldo visual distinto por escena en local
        if not guardada:
            print(f"Usando escena visual de respaldo distinta para escena {idx}.")
            crear_imagen_respaldo(nombre, idx)

        rutas.append(nombre)
        if idx < num_escenas - 1:
            time.sleep(2)

    return rutas


def montar_video(rutas_imagenes: list[str]):
    duracion_total = obtener_duracion_audio("voz.mp3")
    duracion_escena = duracion_total / len(rutas_imagenes)
    fps = 25

    clips_intermedios = []
    for idx, img_path in enumerate(rutas_imagenes):
        clip_path = f"clip_{idx}.mp4"
        frames_escena = max(int(duracion_escena * fps), 25)
        # Alterna dirección de zoom/paneo entre escenas para dar más dinamismo
        if idx % 2 == 0:
            filtro_zoom = f"zoompan=z='min(zoom+0.0006,1.14)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames_escena}:s=1080x1920:fps={fps}"
        else:
            filtro_zoom = f"zoompan=z='1.12-0.0004*on':x='iw*0.2*(1-on/{frames_escena})':y='ih*0.2*(on/{frames_escena})':d={frames_escena}:s=1080x1920:fps={fps}"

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
                f"{filtro_zoom},"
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
