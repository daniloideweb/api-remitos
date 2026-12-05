import gc
import os
import re
import io
import json
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from collections import defaultdict
import requests
from PIL import Image, ImageOps, ImageChops
from fastapi import FastAPI, Query, HTTPException, BackgroundTasks
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from google import genai
from google.genai import types

try:
    import fitz  # PyMuPDF para separar/renderizar páginas de PDF
    HAS_FITZ = True
except ImportError:
    HAS_FITZ = False

app = FastAPI(
    title="API Extracción de Remitos y Facturas Raosa",
    description="Servicio de visión e IA con renderizado PDF por lotes, consolidación en Python, redespacho, caché histórico y persistencia en Sheets.",
    version="2.32.2"
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

client = genai.Client()

# URL del Webhook de Google Apps Script vinculado a la planilla de auditoría
WEBHOOK_SHEETS_URL = "https://script.google.com/macros/s/AKfycbwO2qETBxvbs9UQy98Lj3rqMZZgiqzp81sxxGAuLfI1yDKMMsQpFj0lcjevXYRW8p6OjA/exec"

# URL de Apps Script (doGet) que devuelva filas con estado == "VALIDADO"
URL_MEMORIA_HISTORICA = "https://script.google.com/macros/s/AKfycbwO2qETBxvbs9UQy98Lj3rqMZZgiqzp81sxxGAuLfI1yDKMMsQpFj0lcjevXYRW8p6OjA/exec"
MEMORIA_TTL_SEGUNDOS = 900

_memoria_cache = {
    "actualizado_en": 0.0,
    "por_cuit": {}
}

# Registro en memoria para el conteo de llamados diarios (clave: "YYYY-MM-DD")
registro_llamados = defaultdict(int)


def registrar_llamado():
    hoy = datetime.now().strftime("%Y-%m-%d")
    registro_llamados[hoy] += 1


def refrescar_memoria_historica() -> int:
    if not URL_MEMORIA_HISTORICA:
        _memoria_cache["actualizado_en"] = time.time()
        return len(_memoria_cache["por_cuit"])
    try:
        res = requests.get(URL_MEMORIA_HISTORICA, timeout=5)
        if res.status_code == 200:
            datos = res.json()
            mapa = {}
            if isinstance(datos, list):
                for fila in datos:
                    cuit = re.sub(r"\D", "", str(fila.get("cuit_rem") or ""))
                    if cuit and str(fila.get("estado") or "").upper() == "VALIDADO":
                        mapa[cuit] = {
                            "cond_pago": fila.get("cond_pago"),
                            "regla_sap": bool(fila.get("regla_sap")),
                            "ejemplo_nro": fila.get("nro")
                        }
            _memoria_cache["por_cuit"] = mapa
            _memoria_cache["actualizado_en"] = time.time()
    except Exception:
        pass
    return len(_memoria_cache["por_cuit"])


def obtener_memoria_por_cuit(cuit_rem: str | None) -> dict | None:
    if not cuit_rem:
        return None
    clave = re.sub(r"\D", "", str(cuit_rem))
    if not clave:
        return None

    ahora = time.time()
    if URL_MEMORIA_HISTORICA and (ahora - _memoria_cache["actualizado_en"] > MEMORIA_TTL_SEGUNDOS):
        refrescar_memoria_historica()

    return _memoria_cache["por_cuit"].get(clave)


def enviar_a_google_sheets(resultado_ia: dict):
    try:
        comprob = resultado_ia.get("comprob", {})
        rem = resultado_ia.get("rem", {})
        nro_principal = comprob.get("nro") or "N/D"
        otros = comprob.get("otros_nro") or []

        texto_comprobante = nro_principal
        if otros:
            texto_comprobante = f"{nro_principal} (+ {', '.join(otros)})"

        payload = {
            "comprobante": texto_comprobante,
            "remitente": rem.get("rs"),
            "cuit_rem": rem.get("cuit"),
            "destinatario": resultado_ia.get("dest", {}).get("rs"),
            "flete": resultado_ia.get("flete", {}).get("cond_pago"),
            "estado": "AUTO"
        }
        requests.post(WEBHOOK_SHEETS_URL, json=payload, timeout=4)
    except Exception:
        pass


# Cargar el listado oficial de localidades desde emi_loca.txt
def cargar_localidades() -> str:
    try:
        ruta_archivo = os.path.join(os.path.dirname(__file__), "emi_loca.txt")
        if os.path.exists(ruta_archivo):
            with open(ruta_archivo, "r", encoding="utf-8") as f:
                return f.read()
    except Exception:
        pass
    return "00001,CORRIENTES CAPITAL,Corrientes"


LISTADO_LOCALIDADES = cargar_localidades()


class RemitoRequest(BaseModel):
    archivo_url: str = Field(..., description="URL de Google Drive del comprobante")


def obtener_id_drive(url: str) -> str:
    match = re.search(r"/d/([a-zA-Z0-9_-]+)", url)
    if match:
        return match.group(1)
    match = re.search(r"id=([a-zA-Z0-9_-]+)", url)
    if match:
        return match.group(1)
    return url


def normalizar_imagen(file_bytes: bytes, mime_type: str) -> tuple[bytes, str]:
    if not mime_type.startswith("image/"):
        return file_bytes, mime_type
    img = None
    bg = None
    diff = None
    buffer = None
    try:
        img = Image.open(io.BytesIO(file_bytes))
        img = ImageOps.exif_transpose(img)

        if img.mode in ("RGBA", "P"):
            img = img.convert("RGB")

        bg = Image.new(img.mode, img.size, (255, 255, 255))
        diff = ImageChops.difference(img, bg)
        diff = ImageChops.add(diff, diff, 2.0, -100)
        bbox = diff.getbbox()
        if bbox:
            img = img.crop(bbox)

        img.thumbnail((1280, 1280))

        buffer = io.BytesIO()
        img.save(buffer, format="JPEG", quality=82, optimize=True)
        return buffer.getvalue(), "image/jpeg"
    except Exception:
        return file_bytes, mime_type
    finally:
        for obj in (buffer, diff, bg, img):
            if obj is not None:
                try:
                    obj.close()
                except Exception:
                    pass
        del buffer, diff, bg, img


def renderizar_rango_pdf(pdf_bytes: bytes, inicio: int, fin: int, dpi: int = 140) -> list[tuple[int, bytes, str]]:
    lote = []
    doc = None
    try:
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
        total = len(doc)
        limite = min(fin, total)
        zoom = dpi / 72.0
        matriz = fitz.Matrix(zoom, zoom)

        for idx in range(inicio, limite):
            pagina = doc[idx]
            pix = pagina.get_pixmap(matrix=matriz, alpha=False)
            img_bytes = pix.tobytes("jpeg")
            del pix
            norm_bytes, norm_mime = normalizar_imagen(img_bytes, "image/jpeg")
            del img_bytes
            lote.append((idx, norm_bytes, norm_mime))
    finally:
        if doc is not None:
            try:
                doc.close()
            except Exception:
                pass
        del doc
    return lote


def _es_respuesta_valida(res: requests.Response) -> bool:
    if res.status_code != 200 or not res.content:
        return False
    cabecera = res.content[:150].lower()
    if res.content.startswith(b"<!DOCTYPE html>") or b"<html" in cabecera:
        return False
    return True


def descargar_archivo_drive(url: str) -> tuple[bytes, str]:
    file_id = obtener_id_drive(url)
    session = requests.Session()
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
    }

    download_url = f"https://drive.usercontent.google.com/download?id={file_id}&export=download&authuser=0"
    res = session.get(download_url, headers=headers, timeout=20)
    if "confirm=" in res.text:
        token = re.search(r"confirm=([0-9A-Za-z_]+)", res.text)
        if token:
            res = session.get(f"{download_url}&confirm={token.group(1)}", headers=headers, timeout=20)

    if not _es_respuesta_valida(res):
        alt_url = f"https://lh3.googleusercontent.com/d/{file_id}=s1600"
        res = session.get(alt_url, headers=headers, timeout=20)

    if not _es_respuesta_valida(res):
        raise HTTPException(
            status_code=400,
            detail="No se pudo descargar la imagen o documento de Drive. Verifique que el archivo tenga acceso en 'Cualquier persona con el enlace'."
        )

    content_type = res.headers.get("Content-Type", "").lower()
    if res.content.startswith(b"%PDF") or "pdf" in content_type:
        mime_type = "application/pdf"
    elif res.content.startswith(b"\x89PNG") or "png" in content_type:
        mime_type = "image/png"
    else:
        mime_type = "image/jpeg"

    if mime_type == "application/pdf":
        return res.content, mime_type

    clean_bytes, clean_mime = normalizar_imagen(res.content, mime_type)
    return clean_bytes, clean_mime


def normalizar_nro_12_digitos(nro_raw) -> str | None:
    if not nro_raw:
        return None
    texto = str(nro_raw).strip()
    match_pv = re.match(r"^[^\d]*(\d{1,4})\s*[-/]\s*(\d{1,8})[^\d]*$", texto)
    if match_pv:
        pv = match_pv.group(1).zfill(4)
        num = match_pv.group(2).zfill(8)
        return f"{pv}{num}"

    digitos = re.sub(r"\D", "", texto)
    if not digitos:
        return None
    if len(digitos) == 12:
        return digitos
    if len(digitos) < 12:
        return digitos.zfill(12)
    return digitos[-12:]


def parsear_monto(valor) -> float | None:
    if valor is None or isinstance(valor, bool):
        return None
    if isinstance(valor, (int, float)):
        return float(valor)
    texto = str(valor).strip()
    if not texto:
        return None
    texto = re.sub(r"[^\d,.-]", "", texto)
    if not texto:
        return None
    if "," in texto and "." in texto:
        if texto.rfind(",") > texto.rfind("."):
            texto = texto.replace(".", "").replace(",", ".")
        else:
            texto = texto.replace(",", "")
    elif "," in texto:
        partes = texto.split(",")
        if len(partes[-1]) == 2:
            texto = texto.replace(".", "").replace(",", ".")
        else:
            texto = texto.replace(",", "")
    try:
        return float(texto)
    except ValueError:
        return None


def _construir_config_rapida() -> types.GenerateContentConfig:
    try:
        return types.GenerateContentConfig(
            response_mime_type="application/json",
            thinking_config=types.ThinkingConfig(thinking_budget=0)
        )
    except Exception:
        return types.GenerateContentConfig(
            response_mime_type="application/json"
        )


CONFIG_RAPIDA = _construir_config_rapida()


def llamar_gemini_una_parte(part_bytes: bytes, part_mime: str, es_pagina_adicional: bool = False) -> dict:
    contexto_hoja = (
        "Esta es una página adicional del mismo legajo. Enfocate en extraer los comprobantes y sus respectivos importes presentes en esta hoja (y los datos de remitente/destinatario si la primera hoja era una guía interna de Expreso Taragüi hacia Transporte Raosa)."
        if es_pagina_adicional
        else "Analiza este comprobante o primera hoja del envío y extrae los datos solicitados."
    )

    bloque_localidades = (
        f"LISTADO OFICIAL DE LOCALIDADES Y CÓDIGOS:\n{LISTADO_LOCALIDADES}"
        if not es_pagina_adicional
        else "Para 'cod_loc' en páginas adicionales, extrae el código correspondiente del destino si esta hoja contiene el remito principal, o coloca null si ya fue cubierto."
    )

    prompt_instrucciones = f"""
    Sos un experto liquidador y auditor documental de Transporte Raosa S.R.L.
    {contexto_hoja}

    INSTRUCCIÓN DE LECTURA Y ORIENTACIÓN:
    La imagen puede estar invertida o rotada. Determina la orientación correcta antes de extraer los datos.

    {bloque_localidades}

    REGLAS DE EXTRACCIÓN Y FORMATO:
    - CASO ESPECIAL REDESPACHO EXPRESO TARAGÜI S.R.L. (MUY IMPORTANTE):
      Cuando el documento sea una **Guía de Carga o Factura de EXPRESO TARAGUI S.R.L.**, existen dos escenarios distintos:
      1. **Guía de Taragüi dirigida a Transporte Raosa (`ignorar_hoja_taragui: true`)**: Si en la Guía de Taragüi el campo `REMITENTE` dice "EXPRESO TARAGUI" y/o el `DESTINATARIO` dice "TRANSPORTE RAOSA", esa hoja es solo una guía interna de traslado entre transportes y NO tiene los datos del envío. Marcá `"ignorar_hoja_taragui": true`, dejá `comprobantes_detectados: []`, pero extraé en `"valor_declarado_respaldo"` el importe numérico que figura en **`VALORES DECLARADOS DE LAS MERCADERIAS $`** (por ejemplo `151000.00`, o `null` si no figura) para usarlo como respaldo únicamente si el remito adjunto del cliente no tiene valor declarado.
      2. **Guía de Taragüi con datos reales de Remitente y Destinatario (`ignorar_hoja_taragui: false`, `es_guia_taragui_completa: true`)**: Si en la Guía de Taragüi el `REMITENTE` y el `DESTINATARIO` son los clientes reales del envío (por ejemplo, Remitente "ROS Y GRAN S.R.L" y Destinatario "CARAUNI HNOS"), debés tomar **esta Guía de Taragüi como referencia principal**:
         - Extraé `rem` y `dest` directamente de los bloques `REMITENTE` y `DESTINATARIO` de la Guía de Taragüi (limpiando códigos internos entre paréntesis como `(136727)` o `(137432)` de la razón social).
         - Para `comprobantes_detectados`: tomá **como número de comprobante el número de la Guía de Carga o Factura de Expreso Taragüi** (por ejemplo, `000100163492`, normalizado a 12 dígitos) y como `'valor'` el monto impreso en **`VALORES DECLARADOS DE LAS MERCADERIAS $`** (por ejemplo, `1599292.48`).
         - Para `'cond_pago'`: extraé `'ORIGEN'` o `'DESTINO'` según indique **`FLETE A COBRAR EN:`** en la Guía de Taragüi (si dice `Origen` -> `'ORIGEN'`, si dice `Destino` -> `'DESTINO'`).

    - Remitente y Destinatario (para el resto de los comprobantes):
      * Remitente ('rem'):
        Inspecciona el comprobante en busca de sellos o marcas de redespacho. Si detectas alguna de las siguientes empresas, debés asignar **estrictamente** los datos maestros oficiales de nuestra base (reemplazando al cliente original del membrete):
          1. **EXPRESO LUJAN DE CUYO S.A.** (Sello ovalado/circular rojo):
             - rs: "EXPRESO LUJAN DE CUYO S.A."
             - cuit: "30566258869"
             - dom: "CTC"
             - cod_loc: "00110"
          2. **ESA LOGISTICA S.A.** (Sello rectangular "DESPACHO POR CUENTA ESA LOGISTICA S.A."):
             - rs: "ESA LOGISTICA S.A."
             - cuit: "30707752250"
             - dom: "MONTEAGUDO 630"
             - cod_loc: "00110"
          3. **ENTREGAR S.A.** (Sello rectangular "CUENTA CORRIENTE ENTREGAR"):
             - rs: "ENTREGAR S.A."
             - cuit: "30707123873"
             - dom: "CORRIENTES Nº 531"
             - cod_loc: "00110"
        Si no existe ningún sello de redespacho ni es una Guía completa de Taragüi, extrae los datos habituales del membrete superior del documento.
        Para el correo ('email') del remitente, extraelo si figura; si no, coloca null.
      * Destinatario ('dest.rs'):
        Si el destinatario corresponde a una persona física (por ejemplo, cuando figura con DNI o es claramente el nombre y apellido de una persona y NO una empresa, sociedad o comercio), devolvelo en formato **Apellido(s) primero y Nombre(s) después**, sin coma (ej. si figura "Jose Nicolas Gimenez", devolvé "Gimenez Jose Nicolas"). Si es una empresa, razón social o comercio (S.A., S.R.L., SAS, Ltda., Coop., Suc., Hnos, etc.) o ya viene como apellido y nombre, respetá su denominación tal como figura.
      * Teléfono ('tel'): Extrae un único número telefónico priorizando celular ('prefijo' sin el 0 inicial, 'numero' sin el prefijo móvil 15). Si no existe, null.
    - Código de Localidad ('cod_loc') para el Destinatario: Búscala en el Listado Oficial y asigna el código numérico correspondiente (ej: "00001"). Si no se encuentra, coloca null.
    - CUIT / DNI: El campo 'cuit' debe extraerse SIN guiones ni separadores (11 dígitos para empresas, 8 para DNI). Si no hay CUIT o DNI explícito, coloca null.

    - Comprobantes en esta hoja ('comprobantes_detectados'):
      * Enumera en orden de aparición cada comprobante visible en esta hoja:
        - 'tipo': "REMITO" si es un remito, o "FACTURA" si es una factura (o "GUIA" si es una Guía de Carga de Expreso Taragüi con datos completos).
        - 'nro': Número del comprobante normalizado a 12 dígitos continuos sin letras ni guiones (4 dígitos de punto de venta + 8 dígitos de número, ej. "1208-11326" -> "120800011326" o "R00108-00217613" -> "010800217613").
          REGLA SAP (MOLINOS RÍO DE LA PLATA + EXPRESO LUJÁN DE CUYO): Si el comprobante corresponde a Molinos Río de la Plata y está redespachado por Expreso Luján de Cuyo, **NO** uses el número superior del remito; tomá **estrictamente** el número del recuadro **"Entrega SAP"** (ej. si figura "0081039877", normalizalo a 12 dígitos -> "000081039877").
        - 'valor': Si es REMITO o GUIA de Expreso Taragüi completa, extrae su valor declarado o importe monetario impreso (como "MONTO GRAVADO", "VALORES DECLARADOS DE LAS MERCADERIAS" o valor declarado) en formato numérico (float). Analizá cada hoja por separado y extraé el importe de cada remito aunque haya varias páginas o leyendas comerciales (como "Sin cargo por acuerdo comercial" o notas de crédito); solo devolvé null si no figura ningún importe numérico explícito en ese comprobante o si aplica la excepción de remitos de Molinos redespachados por Expreso Luján de Cuyo sin importe monetario expreso. Si es FACTURA, su subtotal neto gravado sin IVA ni impuestos (float).

    - Flete:
      * 'cond_pago': **SOLO** si se detecta redespacho de **Expreso Luján de Cuyo S.A.**, **ESA Logística S.A.** o **Entregar S.A.**, asigna obligatoriamente `'ORIGEN'`. En Guías de Expreso Taragüi con clientes reales, usá el valor indicado en `FLETE A COBRAR EN:`. En los demás casos, extrae `'ORIGEN'` o `'DESTINO'` según figure en el comprobante, o usa `'DESTINO'` por defecto si no está indicado.
      * 'cr': true si indica contrarreembolso o C/R, de lo contrario false.
      * 'monto_cr': Monto numérico si hay contrarreembolso, de lo contrario null.
    - EXCLUYE COMPLETAMENTE: fecha del comprobante, códigos postales, datos de carga, observaciones y total general con impuestos de las facturas.

    Estructura JSON ESTRICTA Y FIJA (Mantener siempre todas las claves devolviendo null si están vacías):
    {{
      "ignorar_hoja_taragui": bool,
      "es_guia_taragui_completa": bool,
      "valor_declarado_respaldo": float o null,
      "rem
