"""Regras puras; sem banco, rede ou segredos em codigo."""
import base64
import hashlib
import hmac
import json
import os
import re
import time
from datetime import timedelta
from urllib.parse import urlsplit

from cryptography.hazmat.primitives.asymmetric import ec

FUSOS = ("America/Sao_Paulo", "America/Manaus", "America/Belem",
         "America/Fortaleza", "America/Recife", "America/Bahia", "America/Maceio",
         "America/Araguaina", "America/Cuiaba", "America/Campo_Grande",
         "America/Porto_Velho", "America/Boa_Vista", "America/Rio_Branco",
         "America/Eirunepe", "America/Santarem", "America/Noronha")
ATIVOS = {"agendado", "confirmado", "reagendado"}
EVENTOS = {"CRIADO", "CONFIRMADO", "REAGENDADO", "CANCELADO"}
PERFIS = {"admin", "gerente", "recepcao", "barbeiro"}
HOSTS = {"fcm.googleapis.com", "updates.push.services.mozilla.com", "web.push.apple.com"}
SUFIXOS = (".notify.windows.com", ".push.apple.com", ".push.services.mozilla.com")


def flag(nome):
    return os.getenv(nome, "").strip().lower() in ("1", "sim", "true")


def b64(data):
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def unb64(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        raise ValueError("Codificacao invalida.")
    return base64.b64decode(value+"="*(-len(value)%4), altchars=b"-_", validate=True)


def sha(valor):
    return hashlib.sha256(valor.encode("utf-8")).hexdigest()


def public_key(valor):
    raw = unb64(valor)
    if len(raw) != 65 or raw[0] != 4:
        raise ValueError("Chave publica invalida.")
    ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), raw)
    return valor


def validar_inscricao(d):
    endpoint = d["endpoint"]
    if not isinstance(endpoint, str) or len(endpoint)>2048 or any(ord(c)<33 or ord(c)>126 for c in endpoint):
        raise ValueError("Endpoint invalido.")
    parsed = urlsplit(endpoint)
    host = parsed.hostname or ""
    if (parsed.scheme != "https" or parsed.username is not None or parsed.password is not None
            or parsed.port not in (None,443) or parsed.fragment or not parsed.path.startswith("/")
            or parsed.path == "/" or not (host in HOSTS or any(host.endswith(x) for x in SUFIXOS))):
        raise ValueError("Servico push nao permitido.")
    # Hostnames must be ordinary DNS names, no escapes or IP literals.
    if not re.fullmatch(r"[a-z0-9.-]+", host):
        raise ValueError("Host invalido.")
    keys = d["keys"]
    public_key(keys["p256dh"])
    if len(unb64(keys["auth"])) != 16:
        raise ValueError("Chave auth invalida.")
    return {"endpoint":endpoint,"keys":{"p256dh":keys["p256dh"],"auth":keys["auth"]}}


def _secret():
    raw = unb64(os.getenv("BARBSIST_PUSH_RESERVA_SECRET",""))
    if len(raw)<32:
        raise ValueError("Segredo de reserva indisponivel.")
    return raw


def gerar_capacidade(barbearia_id, agendamento_id, cliente_id, now=None):
    if not flag("BARBSIST_PUSH_API_ATIVA") or not cliente_id:
        return None
    try:
        key = _secret()
        timestamp = int(time.time() if now is None else now)
        body = b64(json.dumps({"v":1,"b":int(barbearia_id),"a":int(agendamento_id),
                               "c":int(cliente_id),"exp":timestamp+1800,
                               "n":b64(os.urandom(16))}, separators=(",",":")).encode())
        return body+"."+b64(hmac.digest(key,body.encode(),"sha256"))
    except (ValueError, TypeError, KeyError):
        # A falta da capacidade nunca desfaz uma reserva ja confirmada.
        return None


def validar_capacidade(token, now=None):
    if not isinstance(token,str) or len(token)>1024:
        raise ValueError("Capacidade invalida.")
    body, sig = token.split(".")
    key = _secret()
    if not hmac.compare_digest(hmac.digest(key,body.encode(),"sha256"), unb64(sig)):
        raise ValueError("Capacidade invalida.")
    obj = json.loads(unb64(body))
    timestamp = int(time.time() if now is None else now)
    if obj.get("v")!=1 or type(obj.get("exp")) is not int or not timestamp < obj["exp"] <= timestamp+1800:
        raise ValueError("Capacidade expirada.")
    for k in ("b","a","c"):
        if type(obj.get(k)) is not int or obj[k]<=0:
            raise ValueError("Capacidade invalida.")
    return obj


def chave_guest(value):
    if len(unb64(value))!=32:
        raise ValueError("Identificador de dispositivo invalido.")
    return sha(value)


def telefone_whatsapp(value):
    digits = re.sub(r"\D","",value or "")
    if digits.startswith("55") and len(digits) in (12,13): digits=digits[2:]
    if not re.fullmatch(r"[1-9]\d{9,10}",digits): return ""
    if int(digits[:2])<11 or (len(digits)==11 and digits[2]!="9") or (len(digits)==10 and digits[2]=="0"):
        return ""
    return "55"+digits


def tarefas_devidas(evento, status, inicio, ocorrido, agora, lembrete24=True, lembrete1=True):
    """Recebe instantes UTC aware, gera (tipo, expira, somente_cliente)."""
    if evento not in EVENTOS:
        return []
    tarefas=[]
    ativo=status in ATIVOS
    prazo=ocorrido+timedelta(minutes=15)
    if ocorrido <= agora < prazo and ((evento=="CANCELADO" and status=="cancelado") or
                                      (ativo and agora < inicio)):
        tarefas.append((evento,prazo if evento=="CANCELADO" else min(prazo,inicio),False))
    if not ativo or agora >= inicio:
        return tarefas
    for horas, enabled, janela in ((24,lembrete24,30),(1,lembrete1,15)):
        devido=inicio-timedelta(hours=horas)
        expira=min(inicio,devido+timedelta(minutes=janela))
        # Nao reproduz lembretes atrasados nem dispara lembrete 24h para reservas recentes.
        if enabled and ocorrido <= devido <= agora < expira:
            tarefas.append((f"LEMBRETE_{horas}H",expira,True))
    return tarefas


def classificar_envio(http, tentativas):
    if http is not None and 200<=http<300: return "ACEITO",0
    if http in (404,410): return "INSCRICAO_INVALIDA",0
    if (http is None or http==429 or 500<=http<=599) and tentativas<5:
        return "REPETIR",min(900,30*(2**(tentativas-1)))
    return "FALHOU",0


def corpo_push(tipo, destino, tag):
    titulos={"CRIADO":"Agendamento registrado", "CONFIRMADO":"Agendamento confirmado",
             "REAGENDADO":"Agendamento atualizado", "CANCELADO":"Agendamento cancelado",
             "LEMBRETE_24H":"Lembrete de agendamento", "LEMBRETE_1H":"Lembrete de agendamento",
             "AVISO":"Aviso do BarbSist"}
    return {"title":titulos.get(tipo,"BarbSist"),"body":"Abra o BarbSist para acompanhar.",
            "path":destino,"tag":tag}
