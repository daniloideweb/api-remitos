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
    version="2.33.1"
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

# Archivo editable en el repo con CUITs de clientes que siempre llevan flete ORIGEN
RUTA_CLIENTES_ORIGEN = os.path.join(os.path.dirname(__file__), "clientes_flete_origen.txt")
CLIENTES_ORIGEN_TTL_SEGUNDOS = 60
_clientes_origen_cache = {
    "cargado_en": 0.0,
    "cuits": set()
}

DATOS_MAESTROS_LABORATORIOS_MAR = {
    "rs": "CALVAROSO ROBERTO JOSE VICKY AEROTRANSPORTADORA",
    "cuit": "20085918525",
    "dom": "FRAGATA PTE. SARMIENTO 2163",
    "cod_loc": "00110",
    "tel": {"prefijo": "11", "numero": "54102655"},
    "email": "maramburu@monroeamericana.com.ar"
}

# Indicativos interurbanos (prefijos de área) de Argentina (sin el 0 inicial)
PREFIJOS_AR_2 = {"11"}

PREFIJOS_AR_3 = {
    "220", "221", "223", "230", "236", "249",
    "260", "261", "264", "266",
    "280", "291", "294", "297", "299",
    "336", "341", "342", "343", "345", "348",
    "351", "353", "358",
    "362", "364",
    "370", "376", "379",
    "380", "381", "383", "385", "387", "388"
}

PREFIJOS_AR_4 = {
    "2202", "2221", "2223", "2224", "2225", "2226", "2227", "2229",
    "2241", "2242", "2243", "2244", "2245", "2246",
    "2252", "2254", "2255", "2257",
    "2261", "2262", "2264", "2265", "2266", "2267", "2268",
    "2271", "2272", "2273", "2274",
    "2281", "2283", "2284", "2285", "2286",
    "2291", "2292", "2293", "2296", "2297",
    "2302", "2314", "2316", "2317",
    "2320", "2322", "2323", "2324", "2325", "2326",
    "2331", "2333", "2334", "2335", "2336", "2337", "2338",
    "2342", "2343", "2344", "2345", "2346",
    "2352", "2353", "2354", "2355", "2356", "2357", "2358",
    "2392", "2393", "2394", "2395", "2396",
    "2473", "2474", "2475", "2477", "2478",
    "2622", "2624", "2625", "2626",
    "2646", "2647", "2648",
    "2651", "2652", "2655", "2656", "2657", "2658",
    "2901", "2902", "2903",
    "2920", "2921", "2922", "2923", "2924", "2925", "2926", "2927", "2928", "2929",
    "2931", "2932", "2933", "2934", "2935", "2936",
    "2940", "2942", "2945", "2946", "2948",
    "2952", "2953", "2954",
    "2962", "2963", "2964", "2966",
    "2982", "2983",
    "3327", "3329", "3382", "3385", "3387", "3388",
    "3400", "3401", "3402", "3404", "3405", "3406", "3407", "3408", "3409",
    "3435", "3436", "3437", "3438",
    "3442", "3444", "3445", "3446", "3447",
    "3454", "3455", "3456", "3458",
    "3460", "3462", "3463", "3464", "3465", "3466", "3467", "3468", "3469",
    "3471", "3472", "3476",
    "3482", "3483", "3487", "3489",
    "3521", "3522", "3524", "3525",
    "3532", "3533", "3537",
    "3541", "3542", "3543", "3544", "3546", "3547", "3548", "3549",
    "3562", "3563", "3564",
    "3571", "3572", "3573", "3574", "3575", "3576",
    "3582", "3583", "3584", "3585",
    "3624",
    "3644",
    "3711", "3715", "3716", "3718",
    "3721", "3722", "3725", "3726",
    "3731", "3732", "3734", "3735",
    "3741", "3743",
    "3751", "3754", "3755", "3756", "3757", "3758",
    "3764", "3765",
    "3772", "3773", "3774", "3775", "3777",
    "3781", "3782", "3786",
    "3794", "3795",
    "3821", "3825", "3826", "3827",
    "3832", "3835", "3837", "3838",
    "3841", "3843", "3844", "3845", "3846",
    "3854", "3855", "3856", "3857", "3858",
    "3861", "3862", "3863", "3865", "3867", "3868", "3869",
    "3873", "3876", "3877", "3878",
    "3885", "3886", "3887", "3888",
    "3891", "3892", "3894", "3896"
}

# Registro en memoria para el conteo de llamados diarios (clave: "YYYY-MM-DD")
registro_llamados = defaultdict(int)


def registrar_llamado():
    hoy = datetime.now().strftime("%Y-%m-%d")
    registro_llamados[hoy] += 1


def obtener_cuits_flete_origen() -> set[str]:
    ahora = time.time()
    if (ahora - _clientes_origen_cache["cargado_en"]) <= CLIENTES_ORIGEN_TTL_SEGUNDOS and _clientes_origen_cache["cuits"]:
        return _clientes_origen_cache["cuits"]

    cuits = set()
    try:
        if os.path.exists(RUTA_CLIENTES_ORIGEN):
            with open(RUTA_CLIENTES_ORIGEN, "r", encoding="utf-8") as f:
                for linea in f:
                    limpia = linea.split("#", 1)[0].strip()
                    digitos = re.sub(r"\D", "", limpia)
                    if len(digitos) in (8, 11):
                        cuits.add(digitos)
    except Exception:
        pass

    _clientes_origen_cache["cuits"] = cuits
    _clientes_origen_cache["cargado_en"] = ahora
    return cuits


def es_cliente_flete_origen(cuit: str | None) -> bool:
    if not cuit:
        return False
    clave = re.sub(r"\D", "", str(cuit))
    return bool(clave) and clave in obtener_cuits_flete_origen()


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
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/36.0"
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


def _clave_dedup_comprobante(nro_12: str) -> str:
    return nro_12[-8:] if len(nro_12) >= 8 else nro_12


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


def _limpiar_15_movil(num: str) -> str:
    if num.startswith("15") and len(num) > 7:
        return num[2:]
    return num


def _normalizar_telefono(tel: dict | None) -> dict:
    if not isinstance(tel, dict):
        return {"prefijo": None, "numero": None}

    pref = re.sub(r"\D", "", str(tel.get("prefijo") or "")).lstrip("0")
    num = _limpiar_15_movil(re.sub(r"\D", "", str(tel.get("numero") or "")))

    combinado = f"{pref}{num}"
    if combinado.startswith("0") and len(combinado) > 1:
        combinado = combinado.lstrip("0")

    if not combinado:
        return {"prefijo": None, "numero": None}

    # Prioridad 1: prefijos de 3 dígitos explícitos como 364 (evitando que 3644 absorba el 4 del número local)
    if combinado.startswith("364") and len(combinado) > 3:
        return {
            "prefijo": "364",
            "numero": _limpiar_15_movil(combinado[3:]) or None
        }

    # Prioridad 2: prefijo de 2 dígitos (ej. 11)
    if len(combinado) > 2 and combinado[:2] in PREFIJOS_AR_2:
        return {
            "prefijo": combinado[:2],
            "numero": _limpiar_15_movil(combinado[2:]) or None
        }

    # Prioridad 3: prefijos de 3 dígitos del país
    if len(combinado) > 3 and combinado[:3] in PREFIJOS_AR_3:
        return {
            "prefijo": combinado[:3],
            "numero": _limpiar_15_movil(combinado[3:]) or None
        }

    # Prioridad 4: prefijos de 4 dígitos del país
    if len(combinado) > 4 and combinado[:4] in PREFIJOS_AR_4:
        return {
            "prefijo": combinado[:4],
            "numero": _limpiar_15_movil(combinado[4:]) or None
        }

    return {
        "prefijo": pref or None,
        "numero": num or None
    }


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
        "Esta es una página adicional del mismo legajo. Enfocate en extraer los comprobantes y sus respectivos importes presentes en esta hoja (y los datos de remitente/destinatario si la primera hoja era una guía interna de Expreso Taragüi hacia Transporte Raosa, o el CUIT del destinatario si figura en el remito)."
        if es_pagina_adicional
        else "Analiza este comprobante o primera hoja del envío y extrae los datos solicitados."
    )

    bloque_localidades = (
        f"LISTADO OFICIAL DE LOCALIDADES Y CÓDIGOS:\n{LISTADO_LOCALIDADES}"
        if not es_pagina_adicional
        else "Para 'cod_loc' en páginas adicionales, extrae el código correspondiente del destino solo si falta; si esta hoja contiene el CUIT del destinatario ('C.U.I.T.:' en el bloque Señor/es), extraelo en 'dest.cuit' sin guiones."
    )

    plantilla_prompt = """
    Sos un experto liquidador y auditor documental de Transporte Raosa S.R.L.
    __CONTEXTO_HOJA__

    INSTRUCCIÓN DE LECTURA Y ORIENTACIÓN:
    La imagen puede estar invertida o rotada. Determina la orientación correcta antes de extraer los datos.

    __BLOQUE_LOCALIDADES__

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
        Los datos y el CUIT del remitente ('rem.rs' y 'rem.cuit') corresponden **siempre a la parte superior / encabezado / membrete del comprobante** (donde está la razón social que emite el documento).
        **NUNCA** tomes el CUIT de la gráfica o imprenta que imprime el talonario/comprobante (habitualmente ubicado al pie / parte inferior junto a datos de imprenta, C.A.I., VTO, "Fecha de Impresión" o "Gráfica..."). Si en el encabezado figura un CUIT (por ejemplo `C.U.I.T. Nº 30-71205824-9` arriba), usá **ese** CUIT (`30712058249`) y descartá el CUIT de la imprenta de abajo.

        Inspecciona el comprobante en busca de sellos, marcas de redespacho o remitentes maestros. Si detectas alguna de las siguientes empresas/casos, debés asignar **estrictamente** los datos maestros oficiales de nuestra base (reemplazando al cliente original del membrete):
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
          4. **LABORATORIOS MAR S.A.** (Membrete "Laboratorios Mar S.A.", CUIT "30702070682" o Guía de Entrega de "laboratorios mar" / "VICKY de CALVAROSO ROBERTO"):
             - rs: "CALVAROSO ROBERTO JOSE VICKY AEROTRANSPORTADORA"
             - cuit: "20085918525"
             - dom: "FRAGATA PTE. SARMIENTO 2163"
             - cod_loc: "00110"
             - tel: {"prefijo": "11", "numero": "54102655"}
             - email: "maramburu@monroeamericana.com.ar"
        Si no existe ningún sello de redespacho, ni es Laboratorios Mar, ni es una Guía completa de Taragüi, extrae los datos habituales del membrete superior del documento.
        Para el correo ('email') del remitente, extraelo si figura; si no, coloca null.
      * Destinatario ('dest.rs', 'dest.cuit' y 'dest.dom'):
        Si el destinatario corresponde a una persona física (por ejemplo, cuando figura con DNI o es claramente el nombre y apellido de una persona y NO una empresa, sociedad o comercio), devolvelo en formato **Apellido(s) primero y Nombre(s) después**, sin coma (ej. si figura "Jose Nicolas Gimenez", devolvé "Gimenez Jose Nicolas"). Si es una empresa, razón social o comercio (S.A., S.R.L., SAS, Ltda., Coop., Suc., Hnos, etc.) o ya viene como apellido y nombre, respetá su denominación tal como figura (sin comas).
        Extraé también el CUIT/DNI del destinatario en `'dest.cuit'` sin guiones (por ejemplo, si en el bloque del cliente figura `C.U.I.T.: 30-71757311-7`, devolvé `"30717573117"`).
        Extraé el domicilio completo del destinatario en `'dest.dom'` sin recortar tramos finales.
      * Teléfono ('tel'): Extrae un único número telefónico priorizando celular ('prefijo' sin el 0 inicial, 'numero' sin el prefijo móvil 15). Aplicá los indicativos interurbanos oficiales de Argentina (2, 3 o 4 dígitos según corresponda), respetando estrictamente prefijos como `364` (`"prefijo": "364"` y el resto en `"numero"`) y demás códigos de área del país. Si no existe, null.
    - Código de Localidad ('cod_loc') para el Destinatario: Búscala en el Listado Oficial y asigna el código numérico correspondiente (ej: "00001"). Si no se encuentra, coloca null.
    - CUIT / DNI: El campo 'cuit' debe extraerse SIN guiones ni separadores (11 dígitos para empresas, 8 para DNI). Si no hay CUIT o DNI explícito, coloca null.

    - Comprobantes en esta hoja ('comprobantes_detectados'):
      * Enumera en orden de aparición cada comprobante visible en esta hoja:
        - 'tipo': "GUIA" si es una Guía de Entrega o Guía de Carga, "REMITO" si es un remito, o "FACTURA" si es una factura.
          IMPORTANTE PARA GUÍAS DE ENTREGA DE LABORATORIOS MAR: Si esta hoja es una "GUÍA DE ENTREGA" de Laboratorios Mar (ej. "GUÍA DE ENTREGA Nro de 15448"), listá **únicamente** la GUIA (tipo "GUIA", ej. nro "15448") y **NO** agregues los números de remito listados en la tabla de la guía, ya que los remitos reales vienen en sus propias hojas. En las hojas de remitos reales de Laboratorios Mar (ej. "Remito N°: 0001-00111772"), listá cada remito real como tipo "REMITO" con su número completo.
        - 'nro': Número del comprobante normalizado a 12 dígitos continuos sin letras ni guiones (4 dígitos de punto de venta + 8 dígitos de número, ej. "1208-11326" -> "120800011326" o "R00108-00217613" -> "010800217613").
          REGLA SAP (MOLINOS RÍO DE LA PLATA + EXPRESO LUJÁN DE CUYO): Si el comprobante corresponde a Molinos Río de la Plata y está redespachado por Expreso Luján de Cuyo, **NO** uses el número superior del remito; tomá **estrictamente** el número del recuadro **"Entrega SAP"** (ej. si figura "0081039877", normalizalo a 12 dígitos -> "000081039877").
        - 'valor': Si es REMITO o GUIA de Expreso Taragüi completa, extrae su valor declarado o importe monetario impreso (como "MONTO GRAVADO", "VALORES DECLARADOS DE LAS MERCADERIAS" o valor declarado) en formato numérico (float). Analizá cada hoja por separado y extraé el importe de cada remito aunque haya varias páginas o leyendas comerciales (como "Sin cargo por acuerdo comercial" o notas de crédito); solo devolvé null si no figura ningún importe numérico explícito en ese comprobante o si aplica la excepción de remitos de Molinos redespachados por Expreso Luján de Cuyo sin importe monetario expreso. Si es FACTURA, su subtotal neto gravado sin IVA ni impuestos (float).

    - Flete:
      * 'cond_pago': **SOLO** si se detecta redespacho de **Expreso Luján de Cuyo S.A.**, **ESA Logística S.A.**, **Entregar S.A.** o **Laboratorios Mar S.A.** (`CALVAROSO ROBERTO JOSE VICKY AEROTRANSPORTADORA`), asigna obligatoriamente `'ORIGEN'`. En Guías de Expreso Taragüi con clientes reales, usá el valor indicado en `FLETE A COBRAR EN:`. En los demás casos, extrae `'ORIGEN'` o `'DESTINO'` según figure en el comprobante, o usa `'DESTINO'` por defecto si no está indicado.
      * 'cr': true si indica contrarreembolso o C/R, de lo contrario false.
      * 'monto_cr': Monto numérico si hay contrarreembolso, de lo contrario null.
    - EXCLUYE COMPLETAMENTE: fecha del comprobante, códigos postales, datos de carga, observaciones y total general con impuestos de las facturas.

    Estructura JSON ESTRICTA Y FIJA (Mantener siempre todas las claves devolviendo null si están vacías):
    {
      "ignorar_hoja_taragui": bool,
      "es_guia_taragui_completa": bool,
      "valor_declarado_respaldo": float o null,
      "rem": {
        "rs": str o null,
        "cuit": str o null,
        "dom": str o null,
        "cod_loc": str o null,
        "tel": {
          "prefijo": str o null,
          "numero": str o null
        },
        "email": str o null
      },
      "dest": {
        "rs": str o null,
        "cuit": str o null,
        "dom": str o null,
        "cod_loc": str o null,
        "tel": {
          "prefijo": str o null,
          "numero": str o null
        },
        "email": str o null
      },
      "comprobantes_detectados": [
        {
          "tipo": str,
          "nro": str o null,
          "valor": float o null
        }
      ],
      "flete": {
        "cond_pago": str,
        "cr": bool,
        "monto_cr": float o null
      }
    }

    Responde ÚNICAMENTE el JSON crudo respetando exactamente esta estructura completa, sin bloques markdown ni texto adicional.
    """

    prompt_instrucciones = (
        plantilla_prompt
        .replace("__CONTEXTO_HOJA__", contexto_hoja)
        .replace("__BLOQUE_LOCALIDADES__", bloque_localidades)
    )

    part_archivo = types.Part.from_bytes(data=part_bytes, mime_type=part_mime)
    part_texto = types.Part.from_text(text=prompt_instrucciones)
    contenido = types.Content(role="user", parts=[part_archivo, part_texto])

    max_intentos = 2
    ultimo_error = None

    for _ in range(max_intentos):
        try:
            response = client.models.generate_content(
                model="gemini-3.6-flash",
                contents=[contenido],
                config=CONFIG_RAPIDA
            )
            data = json.loads(response.text.strip())
            if isinstance(data, list) and len(data) > 0 and isinstance(data[0], dict):
                return data[0]
            return data
        except Exception as e:
            ultimo_error = str(e)

            if any(err in ultimo_error for err in ["429", "RESOURCE_EXHAUSTED", "503", "UNAVAILABLE"]):
                espera = 1.5
                match_delay = re.search(r"retryDelay':\s*'(\d+)", ultimo_error)
                if match_delay:
                    espera = min(float(match_delay.group(1)) + 0.3, 4.0)
                else:
                    match_sec = re.search(r"retry in (\d+(?:\.\d+)?)s", ultimo_error)
                    if match_sec:
                        espera = min(float(match_sec.group(1)) + 0.3, 4.0)

                time.sleep(espera)
                continue

            break

    raise HTTPException(
        status_code=500,
        detail=f"Error en el procesamiento de visión/IA: {ultimo_error}"
    )


def _es_hoja_taragui_interna(res: dict) -> bool:
    if bool(res.get("ignorar_hoja_taragui")):
        return True
    rem_rs = str((res.get("rem") or {}).get("rs") or "").upper()
    dest_rs = str((res.get("dest") or {}).get("rs") or "").upper()
    if "TARAGUI" in rem_rs and "RAOSA" in dest_rs:
        return True
    if "RAOSA" in dest_rs and not rem_rs:
        return True
    return False


def _es_remitente_laboratorios_mar(rem: dict | None) -> bool:
    if not isinstance(rem, dict):
        return False
    cuit_limpio = re.sub(r"\D", "", str(rem.get("cuit") or ""))
    rs_upper = str(rem.get("rs") or "").upper()
    return (
        cuit_limpio in {"30702070682", "20085918525"}
        or "LABORATORIOS MAR" in rs_upper
        or "CALVAROSO ROBERTO" in rs_upper
    )


def _limpiar_nombre_sin_comas(nombre: str | None) -> str | None:
    if not nombre:
        return None
    limpio = re.sub(r"\s*,\s*", " ", str(nombre))
    limpio = re.sub(r"\s+", " ", limpio).strip()
    return limpio or None


def consolidar_resultados_paginas(resultados_por_pagina: list[dict]) -> dict:
    print(f"[CONSOLIDAR] Cantidad de hojas recibidas: {len(resultados_por_pagina)}", flush=True)

    hojas_validas = []
    valores_respaldo_taragui = []

    for idx, res in enumerate(resultados_por_pagina):
        if isinstance(res, list) and len(res) > 0 and isinstance(res[0], dict):
            res = res[0]
        if not isinstance(res, dict):
            print(f"[CONSOLIDAR] Hoja {idx + 1} sin dict válido: {res}", flush=True)
            continue

        monto_respaldo = parsear_monto(res.get("valor_declarado_respaldo"))
        if monto_respaldo is not None and monto_respaldo > 0:
            valores_respaldo_taragui.append(monto_respaldo)

        if _es_hoja_taragui_interna(res) and len(resultados_por_pagina) > 1:
            print(f"[CONSOLIDAR] Hoja {idx + 1} ignorada (Guía interna Taragüi -> Raosa, respaldo={monto_respaldo})", flush=True)
            continue
        hojas_validas.append((idx, res))

    if not hojas_validas:
        hojas_validas = [
            (idx, res[0] if isinstance(res, list) and res else res)
            for idx, res in enumerate(resultados_por_pagina)
            if isinstance(res, dict) or (isinstance(res, list) and res and isinstance(res[0], dict))
        ]

    guia_taragui_ref = next(
        (res for _, res in hojas_validas if bool(res.get("es_guia_taragui_completa"))),
        None
    )

    base_rem = None
    base_dest = None
    base_flete = None
    todos_detectados = []

    if guia_taragui_ref is not None:
        base_rem = guia_taragui_ref.get("rem")
        base_dest = guia_taragui_ref.get("dest")
        base_flete = guia_taragui_ref.get("flete")
        for item in (guia_taragui_ref.get("comprobantes_detectados") or []):
            if isinstance(item, dict):
                todos_detectados.append(item)
    else:
        for idx, res in hojas_validas:
            detectados_hoja = res.get("comprobantes_detectados") or []
            print(f"[CONSOLIDAR] Hoja {idx + 1} detectados: {detectados_hoja}", flush=True)

            hoja_tiene_guia = any(
                "GUIA" in str((d or {}).get("tipo") or "").strip().upper()
                for d in detectados_hoja
                if isinstance(d, dict)
            )

            rem_actual = res.get("rem")
            if isinstance(rem_actual, dict) and (rem_actual.get("rs") or rem_actual.get("cuit")):
                if base_rem is None or rem_actual.get("rs") in {
                    "EXPRESO LUJAN DE CUYO S.A.",
                    "ESA LOGISTICA S.A.",
                    "ENTREGAR S.A."
                } or _es_remitente_laboratorios_mar(rem_actual):
                    base_rem = rem_actual

            dest_actual = res.get("dest")
            if isinstance(dest_actual, dict):
                if base_dest is None and dest_actual.get("rs"):
                    base_dest = dest_actual
                elif isinstance(base_dest, dict) and not base_dest.get("cuit") and dest_actual.get("cuit"):
                    base_dest["cuit"] = re.sub(r"\D", "", str(dest_actual.get("cuit"))) or dest_actual.get("cuit")

            flete_actual = res.get("flete")
            if isinstance(flete_actual, dict):
                if base_flete is None or flete_actual.get("cond_pago") == "ORIGEN":
                    base_flete = flete_actual

            for item in detectados_hoja:
                if isinstance(item, dict):
                    copia_item = dict(item)
                    copia_item["_desde_hoja_guia"] = hoja_tiene_guia
                    todos_detectados.append(copia_item)

    if isinstance(base_rem, dict):
        if base_rem.get("rs"):
            base_rem["rs"] = _limpiar_nombre_sin_comas(base_rem.get("rs"))
        if base_rem.get("cuit"):
            cuit_rem_limpio = re.sub(r"\D", "", str(base_rem.get("cuit")))
            base_rem["cuit"] = cuit_rem_limpio or None
        base_rem["tel"] = _normalizar_telefono(base_rem.get("tel"))

    if isinstance(base_dest, dict):
        if base_dest.get("rs"):
            base_dest["rs"] = _limpiar_nombre_sin_comas(base_dest.get("rs"))
        if base_dest.get("cuit"):
            cuit_dest_limpio = re.sub(r"\D", "", str(base_dest.get("cuit")))
            if cuit_dest_limpio:
                base_dest["cuit"] = cuit_dest_limpio
        base_dest["tel"] = _normalizar_telefono(base_dest.get("tel"))

    es_lab_mar = _es_remitente_laboratorios_mar(base_rem)
    if es_lab_mar:
        base_rem = {
            "rs": DATOS_MAESTROS_LABORATORIOS_MAR["rs"],
            "cuit": DATOS_MAESTROS_LABORATORIOS_MAR["cuit"],
            "dom": DATOS_MAESTROS_LABORATORIOS_MAR["dom"],
            "cod_loc": DATOS_MAESTROS_LABORATORIOS_MAR["cod_loc"],
            "tel": dict(DATOS_MAESTROS_LABORATORIOS_MAR["tel"]),
            "email": DATOS_MAESTROS_LABORATORIOS_MAR["email"]
        }

    remitos_reales = []
    remitos_en_guia = []
    facturas_validas = []
    guias_validas = []

    for item in todos_detectados:
        tipo = str(item.get("tipo") or "").strip().upper()
        nro_norm = normalizar_nro_12_digitos(item.get("nro"))
        monto = parsear_monto(item.get("valor"))
        desde_hoja_guia = bool(item.get("_desde_hoja_guia"))

        if not nro_norm:
            continue

        entrada = {"nro": nro_norm, "valor": monto}
        if "GUIA" in tipo:
            guias_validas.append(entrada)
        elif "REM" in tipo:
            if desde_hoja_guia:
                remitos_en_guia.append(entrada)
            else:
                remitos_reales.append(entrada)
        elif "FAC" in tipo:
            facturas_validas.append(entrada)

    if guia_taragui_ref is not None:
        seleccionados = guias_validas or remitos_reales or remitos_en_guia or facturas_validas
    elif es_lab_mar and guias_validas:
        remitos_a_usar = remitos_reales if remitos_reales else remitos_en_guia
        seleccionados = guias_validas + remitos_a_usar
    else:
        remitos_todos = remitos_reales or remitos_en_guia
        seleccionados = remitos_todos if remitos_todos else (facturas_validas or guias_validas)

    vistos = {}
    for item in seleccionados:
        nro_actual = item["nro"]
        valor_actual = item["valor"]
        clave_dedup = _clave_dedup_comprobante(nro_actual)
        if clave_dedup not in vistos:
            vistos[clave_dedup] = {"nro": nro_actual, "valor": valor_actual}
        else:
            prev_nro = vistos[clave_dedup]["nro"]
            if prev_nro.startswith("0000") and not nro_actual.startswith("0000"):
                vistos[clave_dedup]["nro"] = nro_actual
            if vistos[clave_dedup]["valor"] is None and valor_actual is not None:
                vistos[clave_dedup]["valor"] = valor_actual

    entradas_unicas = list(vistos.values())
    numeros_unicos = [e["nro"] for e in entradas_unicas]
    nro_principal = numeros_unicos[0] if numeros_unicos else None
    otros_nro = numeros_unicos[1:] if len(numeros_unicos) > 1 else []

    valores_numericos = [e["valor"] for e in entradas_unicas if e["valor"] is not None]

    # Caso 1: si el remito del cliente no trae valor declarado, usar el de Expreso Taragüi
    if not valores_numericos and valores_respaldo_taragui and nro_principal is not None:
        respaldo_elegido = round(sum(valores_respaldo_taragui), 2)
        entradas_unicas[0]["valor"] = respaldo_elegido
        valores_numericos = [respaldo_elegido]

    detalle_comprobantes = [
        {"nro": e["nro"], "valor": e["valor"]}
        for e in entradas_unicas
    ]

    total_val_decl = round(sum(valores_numericos), 2) if valores_numericos else None

    flete_final = base_flete or {
        "cond_pago": "DESTINO",
        "cr": False,
        "monto_cr": None
    }

    if isinstance(base_rem, dict):
        if es_cliente_flete_origen(base_rem.get("cuit")):
            flete_final["cond_pago"] = "ORIGEN"
        else:
            memoria_cuit = obtener_memoria_por_cuit(base_rem.get("cuit"))
            if memoria_cuit and memoria_cuit.get("cond_pago") in {"ORIGEN", "DESTINO"}:
                flete_final["cond_pago"] = memoria_cuit["cond_pago"]

    if es_lab_mar:
        flete_final["cond_pago"] = "ORIGEN"

    print(f"[CONSOLIDAR] Final -> nro={nro_principal}, otros={otros_nro}, val_decl={total_val_decl}", flush=True)

    return {
        "rem": base_rem or {
            "rs": None,
            "cuit": None,
            "dom": None,
            "cod_loc": None,
            "tel": {"prefijo": None, "numero": None},
            "email": None
        },
        "dest": base_dest or {
            "rs": None,
            "cuit": None,
            "dom": None,
            "cod_loc": None,
            "tel": {"prefijo": None, "numero": None},
            "email": None
        },
        "comprob": {
            "nro": nro_principal,
            "otros_nro": otros_nro,
            "val_decl": total_val_decl,
            "comprobantes": detalle_comprobantes
        },
        "flete": flete_final
    }


def procesar_con_gemini(file_bytes: bytes, mime_type: str, background_tasks: BackgroundTasks | None = None) -> dict:
    t_inicio = time.perf_counter()
    print(f"[PROCESAR] MIME recibido: {mime_type}, HAS_FITZ={HAS_FITZ}", flush=True)
    resultados_por_idx = {}

    if mime_type == "application/pdf" and HAS_FITZ:
        try:
            doc_tmp = fitz.open(stream=file_bytes, filetype="pdf")
            total_hojas = len(doc_tmp)
            doc_tmp.close()
            del doc_tmp

            tamano_lote = 4
            with ThreadPoolExecutor(max_workers=tamano_lote) as executor:
                for inicio in range(0, total_hojas, tamano_lote):
                    fin = min(inicio + tamano_lote, total_hojas)
                    lote = renderizar_rango_pdf(file_bytes, inicio, fin)
                    print(f"[PROCESAR] Tanda hojas {inicio + 1}-{fin}/{total_hojas}...", flush=True)

                    futuros = {
                        executor.submit(
                            llamar_gemini_una_parte,
                            hoja_bytes,
                            hoja_mime,
                            (idx > 0)
                        ): idx
                        for idx, hoja_bytes, hoja_mime in lote
                    }

                    for futuro in as_completed(futuros):
                        idx_resuelto = futuros[futuro]
                        resultados_por_idx[idx_resuelto] = futuro.result()

                    del lote, futuros

            resultados_hojas = [resultados_por_idx[i] for i in sorted(resultados_por_idx.keys())]
        except Exception as exc:
            print(f"[PROCESAR] Fallback PDF directo tras error en tandas: {exc}", flush=True)
            resultados_hojas = [llamar_gemini_una_parte(file_bytes, mime_type, es_pagina_adicional=False)]
    else:
        print("[PROCESAR] Procesando hoja 1/1...", flush=True)
        resultados_hojas = [
            llamar_gemini_una_parte(file_bytes, mime_type, es_pagina_adicional=False)
        ]

    del file_bytes, resultados_por_idx
    gc.collect()

    resultado_final = consolidar_resultados_paginas(resultados_hojas)
    if background_tasks is not None:
        background_tasks.add_task(enviar_a_google_sheets, resultado_final)
    else:
        enviar_a_google_sheets(resultado_final)

    print(f"[PROCESAR] Tiempo total de procesamiento: {time.perf_counter() - t_inicio:.2f}s", flush=True)
    return resultado_final


@app.get("/")
def home():
    return {"status": "online", "service": "API Remitos y Facturas Raosa"}


@app.get("/estadisticas/diarias")
def estadisticas_diarias():
    hoy = datetime.now().strftime("%Y-%m-%d")
    return {
        "fecha_actual": hoy,
        "llamados_hoy": registro_llamados[hoy],
        "historico_por_dia": dict(registro_llamados)
    }


@app.post("/refrescar-memoria")
@app.get("/refrescar-memoria")
def endpoint_refrescar_memoria():
    total = refrescar_memoria_historica()
    return {
        "status": "ok",
        "registros_validados_en_cache": total
    }


@app.get("/procesar-remito")
@app.get("/procesar-remito/")
def procesar_remito_get(
    background_tasks: BackgroundTasks,
    archivo_url: str = Query(..., description="URL de Drive del comprobante")
):
    registrar_llamado()
    file_bytes, mime_type = descargar_archivo_drive(archivo_url)
    return procesar_con_gemini(file_bytes, mime_type, background_tasks)


@app.post("/procesar-remito")
@app.post("/procesar-remito/")
def procesar_remito_post(payload: RemitoRequest, background_tasks: BackgroundTasks):
    registrar_llamado()
    file_bytes, mime_type = descargar_archivo_drive(payload.archivo_url)
    return procesar_con_gemini(file_bytes, mime_type, background_tasks)
