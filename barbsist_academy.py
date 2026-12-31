"""BarbSist Academia: catálogo didático versionado, sem dependência de banco ou API Push."""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from fastapi import APIRouter
from fastapi.responses import Response

FALLBACK_SHA = "d9dcf9d70b776c54c3af51d0545584972b85429c4a53913921422e21a4e9cc72"
FALLBACK_COMMIT = "c09f74cab7c354781668b3d04a1407c37001087a"
FALLBACK_VERSION = "1.1.0"
GOOGLE_URL = "https://script.google.com/macros/s/AKfycbydLj0It-ZfIvVr4z9nc6IPiX_wPSsSy2zsxPKs36IMpqKBVthvQ1hCgBt-aNh6Iprt1g/exec"
FALLBACK_PATH = Path(__file__).with_name("academy_catalog_r7.json")
MAX_BYTES = 2_000_000
TTL = 900
RETRY = 60
MAX_STALE = 3600
ROUTE = "/publico/academia/catalogo"
COUNTS_R7 = {"MODULOS":16,"TUTORIAIS":84,"ETAPAS":288,"CARDS":4,"MAPAS":102,"SIMULADORES":84,"MIDIAS":0,"FAQ":27,"PERFIS":3}
HEADERS = {
    "PERFIS": "id nome descricao ordem ativo",
    "MODULOS": "id perfil_id titulo descricao icone ordem ativo versao",
    "TUTORIAIS": "id modulo_id perfil_id titulo resumo conteudo nivel duracao_minutos ordem status versao atualizado_em",
    "ETAPAS": "id tutorial_id titulo descricao instrucao midia_id simulador_id ordem ativo",
    "CARDS": "id modulo_id tutorial_id titulo subtitulo descricao icone cor tipo animacao midia_id acao destino ordem ativo versao",
    "MAPAS": "id mapa_id no_id no_pai_id titulo descricao tipo icone cor posicao_x posicao_y tutorial_id ordem ativo",
    "SIMULADORES": "id tutorial_id titulo tipo_componente configuracao_json midia_id ordem ativo versao",
    "MIDIAS": "id titulo tipo drive_file_id mime_type descricao texto_alternativo status versao",
    "FAQ": "id perfil_id modulo_id pergunta resposta ordem ativo versao",
}
META_KEYS = set("source_commit source_version layout manual_groups first_steps faq_categories cards guide_sections messages links_help owner_image_hint simulation_modes".split())
ID_RE = re.compile(r"^[a-zA-Z0-9_-]{1,140}$")
SHA_RE = re.compile(r"^[a-f0-9]{64}$")
SEMVER_RE = re.compile(r"^(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})$")
TOKEN_RE = SHA_RE
HEX40 = re.compile(r"^[a-f0-9]{40}$")
NUM_FIELDS = {"ordem","posicao_x","posicao_y","duracao_minutos"}

class CatalogError(ValueError):
    """Código fixo: nunca retorna conteúdo remoto ou credenciais ao cliente."""


def fail(code: str):
    raise CatalogError(code)


def require(test, code):
    if not test:
        fail(code)


def unique_pairs(pairs):
    d = {}
    for k, v in pairs:
        require(k not in d, "DUPLICATE_JSON_KEY")
        d[k] = v
    return d


def reject_constant(_):
    fail("INVALID_JSON_CONSTANT")


DECODER = json.JSONDecoder(object_pairs_hook=unique_pairs, parse_constant=reject_constant)


def decode_json(raw: bytes):
    require(0 < len(raw) <= MAX_BYTES, "INVALID_SIZE")
    return DECODER.decode(raw.decode("utf-8", "strict"))


def version_tuple(version: str):
    require(isinstance(version,str) and SEMVER_RE.fullmatch(version), "INVALID_VERSION")
    return tuple(map(int, version.split(".")))


def sha256(raw: bytes):
    return hashlib.sha256(raw).hexdigest()


def _keys(obj, expected):
    return isinstance(obj,dict) and set(obj) == set(expected)


def _small_text(value, max_length=50000):
    return isinstance(value,str) and len(value) <= max_length and "\x00" not in value


def _route(value):
    # A interface preservará permissões e destinos controlados localmente.
    return isinstance(value,str) and re.fullmatch(r"/[a-zA-Z0-9/_-]*",value) is not None and "//" not in value


def validate_metadata(meta, catalog, commit):
    require(_keys(meta,META_KEYS) and meta["source_commit"]==commit,"INVALID_METADATA")
    for key in ("source_version","layout","owner_image_hint"):
        require(_small_text(meta[key]),"INVALID_METADATA_TEXT")
    require(meta["layout"]=="AcademiaBarbsist","INVALID_LAYOUT")
    specs={
        "manual_groups": ("id title icon color route desc",("route",)),
        "first_steps": ("id icon title desc route action items",("route",)),
        "cards": ("id icon title desc color",()),
        "guide_sections": ("id module heading summary title perfil rotas",()),
        "links_help": ("title desc",()),
    }
    for key,(fields,route_fields) in specs.items():
        arr=meta[key]
        require(isinstance(arr,list) and len(arr)<=500,"INVALID_METADATA_LIST")
        for row in arr:
            require(_keys(row,fields.split()),"INVALID_METADATA_ROW")
            for col,v in row.items():
                if col=="items":
                    require(isinstance(v,list) and 0<len(v)<=100 and all(_small_text(x) for x in v),"INVALID_CHECKLIST")
                elif col=="rotas":
                    require(isinstance(v,list) and len(v)<=30 and all(_route(x) for x in v),"INVALID_GUIDE_ROUTE")
                elif col in route_fields:
                    require(_route(v),"INVALID_ROUTE")
                else:
                    require(_small_text(v),"INVALID_METADATA_VALUE")
    require(_keys(meta["messages"],{"portalMessage","agendaMessage"}) and all(_small_text(v) for v in meta["messages"].values()),"INVALID_MESSAGES")
    require(isinstance(meta["faq_categories"],dict) and set(meta["faq_categories"])=={r["id"] for r in catalog["FAQ"]} and all(_small_text(v,200) for v in meta["faq_categories"].values()),"INVALID_FAQ_METADATA")
    require(meta["simulation_modes"]==["Aprender","Praticar"],"INVALID_SIMULATION_MODES")


def validate_catalog(raw: bytes, expected_sha: str | None = None, *, pinned=False):
    digest=sha256(raw)
    require(expected_sha is None or (isinstance(expected_sha,str) and SHA_RE.fullmatch(expected_sha) and digest==expected_sha),"HASH_MISMATCH")
    if pinned:
        require(digest==FALLBACK_SHA,"FALLBACK_HASH_MISMATCH")
    data=decode_json(raw)
    require(_keys(data,{"schema_version","version","source_commit","metadata","catalog"}),"INVALID_SCHEMA")
    require(data["schema_version"]=="1.0.0","UNKNOWN_SCHEMA")
    ver=version_tuple(data["version"])
    require(ver>=version_tuple(FALLBACK_VERSION),"VERSION_DOWNGRADE")
    require(ver!=version_tuple(FALLBACK_VERSION) or digest==FALLBACK_SHA,"R7_IMMUTABLE")
    require(isinstance(data["source_commit"],str) and HEX40.fullmatch(data["source_commit"]),"INVALID_COMMIT")
    cat=data["catalog"]
    require(_keys(cat,HEADERS),"INVALID_TABLES")
    require(cat["MIDIAS"]==[],"MEDIA_NOT_SUPPORTED_R7")  # mídia futura precisa de contrato próprio.
    ids={}
    for name,fields in HEADERS.items():
        rows=cat[name]
        require(isinstance(rows,list) and len(rows)<=3000,"INVALID_TABLE_SIZE")
        found=set()
        for row in rows:
            require(_keys(row,fields.split()),"INVALID_ROW")
            ident=row["id"]
            require(isinstance(ident,str) and ID_RE.fullmatch(ident) and ident not in found,"INVALID_ID")
            found.add(ident)
            for col,val in row.items():
                if col=="ativo":
                    require(type(val) is bool,"INVALID_BOOL")
                elif col in NUM_FIELDS:
                    require(val=="" or type(val) in (int,float) and -100000<=val<=100000,"INVALID_NUMBER")
                else:
                    require(_small_text(val),"INVALID_TEXT")
        ids[name]=found
    require(ids["PERFIS"]=={"proprietario","barbeiro","cliente"},"INVALID_PROFILES")
    def ref(name,value,optional=False):
        require((optional and value=="") or value in ids[name],"INVALID_REFERENCE")
    for r in cat["MODULOS"]:
        ref("PERFIS",r["perfil_id"],True)
    for r in cat["TUTORIAIS"]:
        ref("MODULOS",r["modulo_id"]);ref("PERFIS",r["perfil_id"],True)
    for r in cat["ETAPAS"]:
        ref("TUTORIAIS",r["tutorial_id"]);ref("SIMULADORES",r["simulador_id"],True);ref("MIDIAS",r["midia_id"],True)
    for r in cat["CARDS"]:
        ref("MODULOS",r["modulo_id"],True);ref("TUTORIAIS",r["tutorial_id"],True);ref("MIDIAS",r["midia_id"],True)
    for r in cat["FAQ"]:
        ref("PERFIS",r["perfil_id"],True);ref("MODULOS",r["modulo_id"],True)
    nodes={}
    for r in cat["MAPAS"]:
        ref("CARDS",r["mapa_id"]);ref("TUTORIAIS",r["tutorial_id"],True)
        require((r["mapa_id"],r["no_id"]) not in nodes,"DUPLICATE_MAP_NODE")
        nodes[(r["mapa_id"],r["no_id"])]=r["no_pai_id"]
    for (map_id,node),parent in nodes.items():
        seen={node}
        while parent:
            require((map_id,parent) in nodes and parent not in seen,"INVALID_MAP_PARENT")
            seen.add(parent);parent=nodes[(map_id,parent)]
    step_map={}
    for r in cat["ETAPAS"]:
        step_map.setdefault(r["tutorial_id"],[]).append(r)
    represented=set()
    for r in cat["SIMULADORES"]:
        ref("TUTORIAIS",r["tutorial_id"]);ref("MIDIAS",r["midia_id"],True)
        require(r["tutorial_id"] not in represented and r["tipo_componente"]=="AcademiaPassos","INVALID_SIMULATOR")
        represented.add(r["tutorial_id"])
        conf=DECODER.decode(r["configuracao_json"])
        require(isinstance(conf,dict) and set(conf)<=set("schema area metric rows dados_ficticios periodos".split()) and conf.get("schema")==1 and conf.get("dados_ficticios") is True and type(conf.get("metric")) is bool and _small_text(conf.get("area")) and isinstance(conf.get("rows"),list),"INVALID_SIM_CONFIG")
        steps=sorted(step_map.get(r["tutorial_id"],[]),key=lambda x:x["ordem"])
        require(len(conf["rows"])==len(steps)>0,"INVALID_SIM_STEPS")
        for i,(a,b) in enumerate(zip(conf["rows"],steps),1):
            require(_keys(a,{"label","desc","kind","options"}) and a["label"]==b["titulo"] and a["desc"]==b["descricao"] and b["ordem"]==i and a["kind"] in {"read","button","url","text","choice"} and isinstance(a["options"],list) and all(_small_text(x,500) for x in a["options"]) and (a["kind"]!="choice" or bool(a["options"])),"INVALID_SIM_CONTROL")
        if "periodos" in conf:
            require(isinstance(conf["periodos"],list) and all(_keys(x,{"label","valor"}) and _small_text(x["label"],100) and type(x["valor"]) in (int,float) and 0<=x["valor"]<=1_000_000_000 for x in conf["periodos"]),"INVALID_METRICS")
    require(represented==ids["TUTORIAIS"],"MISSING_SIMULATOR")
    validate_metadata(data["metadata"],cat,data["source_commit"])
    if pinned:
        require(data["source_commit"]==FALLBACK_COMMIT and data["version"]==FALLBACK_VERSION and {k:len(v) for k,v in cat.items()}==COUNTS_R7,"FALLBACK_CONTENT_MISMATCH")
    return Catalog(raw,digest,data["version"])


@dataclass(frozen=True)
class Catalog:
    raw: bytes
    sha: str
    version: str


def extract_envelope(raw: bytes):
    """Recupera os bytes JSON exatos de data, sem reserializar números, unicode ou chaves."""
    require(0<len(raw)<=MAX_BYTES,"INVALID_HTTP_SIZE")
    s=raw.decode("utf-8","strict")
    def ws(i):
        while i<len(s) and s[i] in " \t\r\n": i+=1
        return i
    i=ws(0)
    require(i<len(s) and s[i]=="{","INVALID_ENVELOPE")
    i=ws(i+1);fields={};data_raw=None
    while i<len(s) and s[i]!="}":
        key,end=DECODER.raw_decode(s,i);require(isinstance(key,str) and key not in fields,"DUPLICATE_ENVELOPE_KEY")
        i=ws(end);require(i<len(s) and s[i]==":","INVALID_ENVELOPE")
        start=ws(i+1);val,end=DECODER.raw_decode(s,start);fields[key]=val
        if key=="data":data_raw=s[start:end].encode("utf-8")
        i=ws(end);require(i<len(s),"INVALID_ENVELOPE")
        if s[i]=="}":break
        require(s[i]==",","INVALID_ENVELOPE");i=ws(i+1)
        require(i<len(s) and s[i]!="}","INVALID_ENVELOPE")
    require(i<len(s) and s[i]=="}" and ws(i+1)==len(s),"INVALID_ENVELOPE")
    require(_keys(fields,{"ok","sha256","data"}) and fields["ok"] is True and data_raw is not None,"REMOTE_DENIED")
    return data_raw,fields["sha256"]


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _check_endpoint(url: str):
    require(isinstance(url,str) and re.fullmatch(r"https://script\.google\.com/macros/s/[A-Za-z0-9_-]+/exec",url),"INVALID_GOOGLE_URL")


def _check_redirect(url: str):
    require(isinstance(url,str) and not re.search(r"[\x00-\x20]",url),"INVALID_REDIRECT")
    u=urlsplit(url)
    require(u.scheme=="https" and u.netloc=="script.googleusercontent.com" and not u.fragment,"INVALID_REDIRECT")


def _response_bytes(r):
    require(r.status==200 and r.headers.get_content_type()=="application/json","INVALID_HTTP_RESPONSE")
    body=r.read(MAX_BYTES+1)
    require(0<len(body)<=MAX_BYTES,"INVALID_HTTP_SIZE")
    return body


def fetch_google(url: str, token: str, *, opener=None, timeout=5):
    _check_endpoint(url)
    require(isinstance(token,str) and TOKEN_RE.fullmatch(token),"INVALID_TOKEN")
    opener=opener or build_opener(_NoRedirect())
    payload=json.dumps({"action":"catalog","token":token},separators=(",",":")).encode()
    try:
        with opener.open(Request(url,data=payload,headers={"Content-Type":"application/json","Accept":"application/json"},method="POST"),timeout=timeout) as response:
            body=_response_bytes(response)
    except HTTPError as error:
        try:
            require(error.code in (302,303),"HTTP_REJECTED")
            location=error.headers.get("Location","")
            _check_redirect(location)
        finally:
            error.close()
        # Nunca reenviar o token no redirecionamento do ContentService.
        with opener.open(Request(location,headers={"Accept":"application/json"},method="GET"),timeout=timeout) as response:
            body=_response_bytes(response)
    raw,declared=extract_envelope(body)
    return validate_catalog(raw,declared)


class AcademyCache:
    """Uma atualização por processo. A primeira resposta nunca espera pelo Google."""
    def __init__(self, fallback: Catalog, refresh: Callable[[],Catalog] | None = None, *,
                 clock=time.monotonic, launch=None):
        self.fallback=fallback
        self.refresh=refresh
        self.clock=clock
        self.launch=launch or (lambda target: threading.Thread(target=target,daemon=True,name="academy-refresh").start())
        self._lock=threading.Lock()
        self._cached=None
        self._updated=float("-inf")
        self._next=float("-inf")
        self._running=False

    def _update(self):
        catalog=None
        try:
            catalog=self.refresh()
        except Exception:
            # Erro deliberadamente não contém URL temporária, token, texto remoto ou stack.
            pass
        finally:
            with self._lock:
                now=self.clock()
                if catalog is not None and (self._cached is None or version_tuple(catalog.version)>version_tuple(self._cached.version) or
                    (catalog.version==self._cached.version and catalog.sha==self._cached.sha)):
                    self._cached=catalog
                    self._updated=now
                    self._next=now+TTL
                else:
                    self._next=now+RETRY
                self._running=False

    def get(self):
        with self._lock:
            now=self.clock()
            age=now-self._updated
            value=self._cached
            if value is not None and age<=MAX_STALE:
                source="google_cache" if age<TTL else "google_stale_cache"
            else:
                value=self.fallback
                source="fallback_r7"
            start=bool(self.refresh and not self._running and now>=self._next)
            if start:self._running=True
        if start:
            try:self.launch(self._update)
            except Exception:
                with self._lock:
                    self._running=False;self._next=self.clock()+RETRY
        return value,source


_service=None
_service_lock=threading.Lock()


def get_service():
    global _service
    if _service is None:
        with _service_lock:
            if _service is None:
                base=validate_catalog(FALLBACK_PATH.read_bytes(),FALLBACK_SHA,pinned=True)
                refresh=None
                if os.getenv("BARBSIST_ACADEMY_REMOTE_ENABLED","").lower()=="true":
                    url=os.getenv("BARBSIST_ACADEMY_URL","")
                    token=os.getenv("BARBSIST_ACADEMY_TOKEN","")
                    try:_check_endpoint(url)
                    except CatalogError:url=""
                    if url and TOKEN_RE.fullmatch(token):
                        refresh=lambda:fetch_google(url,token)
                _service=AcademyCache(base,refresh)
    return _service


router=APIRouter(tags=["Academia pública"])


@router.get(ROUTE)
def academia_catalogo():
    try:
        catalog,source=get_service().get()
        body=(json.dumps({"ok":True,"source":source,"sha256":catalog.sha},separators=(",",":"))[:-1].encode()
              +b',"data":'+catalog.raw+b"}")
        return Response(body,media_type="application/json",headers={"Cache-Control":"public, max-age=60","X-Content-Type-Options":"nosniff"})
    except Exception:
        return Response('{"ok":false,"error":"CATALOG_UNAVAILABLE"}',status_code=503,media_type="application/json",headers={"Cache-Control":"no-store"})
