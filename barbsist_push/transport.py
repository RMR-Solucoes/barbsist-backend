"""Adaptador real carregado exclusivamente pelo worker autorizado."""
import ipaddress
import json
import os
import socket
import time
from urllib.parse import urlsplit
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives import serialization
from .core import unb64,b64,public_key,validar_inscricao


def material_vapid():
    raw=unb64(os.getenv("BARBSIST_PUSH_VAPID_PRIVATE",""))
    if len(raw)!=32: raise ValueError("VAPID private invalida.")
    private=ec.derive_private_key(int.from_bytes(raw,"big"),ec.SECP256R1())
    pub=b64(private.public_key().public_bytes(serialization.Encoding.X962,serialization.PublicFormat.UncompressedPoint))
    if pub!=public_key(os.getenv("BARBSIST_PUSH_VAPID_PUBLIC","")): raise ValueError("Par VAPID divergente.")
    sub=os.getenv("BARBSIST_PUSH_VAPID_SUB","").strip()
    if not (sub.startswith("mailto:") or sub.startswith("https://")) or len(sub)>200:
        raise ValueError("Contato VAPID invalido.")
    return private,pub,sub


def enviar(inscricao,payload,ttl):
    # Importar somente quando envio estiver explicitamente habilitado.
    import requests
    from jose import jwt
    from pywebpush import WebPusher, WebPushException
    inscricao=validar_inscricao(inscricao)
    parsed=urlsplit(inscricao["endpoint"])
    host=parsed.hostname
    # Limitacao a provedores conhecidos + resolucao de IP publico + HTTPS, sem proxies/redirecionamento.
    for item in socket.getaddrinfo(host,443,type=socket.SOCK_STREAM):
        if not ipaddress.ip_address(item[4][0]).is_global:
            raise ValueError("Destino de rede invalido.")
    private,pub,sub=material_vapid()
    pem=private.private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.PKCS8,serialization.NoEncryption())
    aud="https://"+host
    token=jwt.encode({"aud":aud,"sub":sub,"exp":int(time.time())+3600},pem,algorithm="ES256")
    class SessaoSegura(requests.Session):
        def request(self,*args,**kwargs):
            kwargs["allow_redirects"]=False
            kwargs["verify"]=True
            return super().request(*args,**kwargs)
    with SessaoSegura() as sess:
        sess.trust_env=False
        try:
            resposta=WebPusher(inscricao,requests_session=sess).send(
                data=json.dumps(payload,separators=(",",":"),ensure_ascii=False),
                headers={"Authorization":f"vapid t={token}, k={pub}"},
                ttl=max(1,min(900,int(ttl))),timeout=10)
            return int(resposta.status_code)
        except WebPushException as exc:
            return int(exc.response.status_code) if getattr(exc,"response",None) is not None else None
        except requests.RequestException:
            return None
