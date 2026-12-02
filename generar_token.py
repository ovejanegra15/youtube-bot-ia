import json
from google_auth_oauthlib.flow import InstalledAppFlow

SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]


def main():
    flow = InstalledAppFlow.from_client_secrets_file("client_secret.json", SCOPES)
    creds = flow.run_local_server(
        port=0,
        access_type="offline",
        prompt="consent",
    )

    token_data = {
        "token": creds.token,
        "refresh_token": creds.refresh_token,
        "token_uri": creds.token_uri or "https://oauth2.googleapis.com/token",
        "client_id": creds.client_id,
        "client_secret": creds.client_secret,
        "scopes": list(creds.scopes or SCOPES),
    }

    with open("token.json", "w", encoding="utf-8") as f:
        json.dump(token_data, f, indent=2)

    if not token_data.get("refresh_token"):
        print(
            "AVISO: No se recibió 'refresh_token'. Revisa la pantalla de consentimiento OAuth "
            "en Google Cloud Console o revoca el acceso previo de la app en tu cuenta de Google "
            "y vuelve a ejecutar este script."
        )
    else:
        print("¡Listo! Se ha guardado token.json con refresh_token.")


if __name__ == "__main__":
    main()
