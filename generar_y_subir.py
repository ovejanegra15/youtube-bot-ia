from datetime import datetime, timezone
import json
import os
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

    if modo == "short":
        prompt = (
            "Crea un guion dinámico en español para un YouTube Short de aproximadamente 1 minuto "
            "(entre 130 y 155 palabras en total) sobre un dato curioso o consejo rápido que "
            "enganche desde los primeros 3 segundos. "
            f"Divide la historia en exactamente {num_escenas} escenas ordenadas cronológicamente. "
            "Para cada escena escribe un fragmento de narración ('texto_escena') y una descripción "
            "visual concreta en inglés ('prompt_imagen') que represente exactamente lo que se cuenta "
            "en esa escena. "
            "Responde ÚNICAMENTE con un JSON válido con las claves: "
            "'titulo', 'descripcion', 'escenas' (lista de objetos con 'texto_escena' y 'prompt_imagen')."
        )
    else:
        prompt = (
            "Crea un guion detallado en español para un vídeo de YouTube de aproximadamente 5 minutos "
            "(entre 720 y 820 palabras en total) sobre un tema interesante, educativo o práctico, "
            "dividido en introducción, desarrollo por puntos y conclusión. "
            f"Divide el guion en exactamente {num_escenas} escenas ordenadas cronológicamente. "
            "Para cada escena escribe un fragmento de narración ('texto_escena') y una descripción "
            "visual concreta en inglés ('prompt_imagen') que ilustre exactamente lo que se explica "
            "en ese momento. "
            "Responde ÚNICAMENTE con un JSON válido con las claves: "
            "'titulo', 'descripcion', 'escenas' (lista de objetos con 'texto_escena' y 'prompt_imagen')."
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
        if not texto_esc or not prompt_img:
            raise ValueError("Una de las escenas no tiene 'texto_escena' o 'prompt_imagen'.")
        narracion_completa.append(texto_esc)
        escenas_limpias.append({"texto_escena": texto_esc, "prompt_imagen": prompt_img})

    data["narracion"] = " ".join(narracion_completa)
    data["prompts_imagen"] = [e["prompt_imagen"] for e in escenas_limpias]
    data["escenas"] = escenas_limpias
    return data, num_escenas


def generar_audio_y_subtitulos(texto: str):
    subprocess.run(
        [
            "edge-tts",
            "--voice",
            "es-ES-AlvaroNeural",
            "--text",
            texto,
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
    # Genera fondos visuales distintos por escena para evitar un único fondo estático
    paletas = [
        ("0x0f172a", "0x1d4ed8"),
        ("0x1e1b4b", "0x7c3aed"),
        ("0x042f2e", "0x0d9488"),
        ("0x27170e", "0xd97706"),
        ("0x2a0c18", "0xe11d48"),
        ("0x111827", "0x059669"),
        ("0x172554", "0x0284c7"),
        ("0x1f1635", "0xc026d3"),
    ]
    c1, c2 = paletas[idx % len(paletas)]
    filtro_fondo = (
        f"gradients=s=1080x1920:c0={c1}:c1={c2}:x0=0:y0=0:x1=1080:y1=1920:duration=1,"
        f"geq=r='r(X,Y)*(0.88+0.12*sin(X/90+Y/120+{idx}))'"
        f":g='g(X,Y)*(0.88+0.12*cos(X/110-Y/95+{idx}))'"
        f":b='b(X,Y)*(0.88+0.12*sin((X+Y)/130+{idx}))'"
    )
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-f",
            "lavfi",
            "-i",
            filtro_fondo,
            "-frames:v",
            "1",
            nombre_archivo,
        ],
        check=True,
    )


def descargar_imagen_valida(url: str, nombre_archivo: str) -> bool:
    try:
        r = requests.get(
            url,
            timeout=45,
            headers={"User-Agent": "Mozilla/5.0"},
        )
        r.raise_for_status()
        content_type = r.headers.get("Content-Type", "").lower()
        if "image" not in content_type or len(r.content) < 5000:
            return False
        with open(nombre_archivo, "wb") as f:
            f.write(r.content)
        # Verifica que FFmpeg reconoce el archivo como imagen válida
        check = subprocess.run(
            ["ffmpeg", "-v", "error", "-i", nombre_archivo, "-f", "null", "-"],
            capture_output=True,
            text=True,
        )
        return check.returncode == 0
    except Exception as exc:
        print(f"Aviso descargando {nombre_archivo}: {exc}")
        return False


def generar_imagenes(prompts_imagen: list[str], num_escenas: int) -> list[str]:
    rutas = []
    for idx, prompt_img in enumerate(prompts_imagen[:num_escenas]):
        encoded = urllib.parse.quote(
            f"{prompt_img}, vertical 9:16, high detail, cinematic lighting"
        )
        urls_candidatas = [
            f"https://image.pollinations.ai/prompt/{encoded}?width=1080&height=1920&nologo=true&seed={idx + 10}",
            f"https://pollinations.ai/p/{encoded}?width=1080&height=1920&nologo=true&seed={idx + 20}",
        ]
        nombre = f"escena_{idx}.jpg"
        descargada = False

        for url in urls_candidatas:
            for intento in range(2):
                if descargar_imagen_valida(url, nombre):
                    print(f"Escena {idx} descargada correctamente.")
                    descargada = True
                    break
                time.sleep(2)
            if descargada:
                break

        if not descargada:
            print(f"Usando fondo visual variado para escena {idx}.")
            crear_imagen_respaldo(nombre, idx)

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
    generar_audio_y_subtitulos(data["narracion"])

    if modo == "largo" and obtener_duracion_audio("voz.mp3") < 270:
        data, num_escenas = generar_guion_y_prompts(
            modo,
            "Amplía bastante más el desarrollo y los ejemplos para que la narración supere las 750 palabras.",
        )
        generar_audio_y_subtitulos(data["narracion"])

    imagenes = generar_imagenes(data["prompts_imagen"], num_escenas)
    montar_video(imagenes)
    subir_a_youtube(data["titulo"], data["descripcion"], modo)
