"""Envio de e-mail por SMTP.

Configuração (variáveis de ambiente ou arquivo .env):
  SMTP_HOST, SMTP_PORT (587 = STARTTLS, 465 = SSL), SMTP_USUARIO, SMTP_SENHA, SMTP_REMETENTE
Sem SMTP_HOST, ou se o envio falhar, a mensagem é gravada em dados/emails/*.eml (só em desenvolvimento)
e o aviso sai no log do servidor — sem incluir tokens de senha no log.
"""
from __future__ import annotations

import logging
import os
import smtplib
import socket
import ssl
import time
from email.message import EmailMessage
from email.utils import formataddr, make_msgid
from pathlib import Path

log = logging.getLogger('escala.correio')


def explica_erro(e: Exception, host: str, porta: int) -> str:
    """Traduz o erro do SMTP em algo que o administrador consiga corrigir."""
    gmail = 'gmail' in host.lower()
    if isinstance(e, smtplib.SMTPAuthenticationError):
        return ('o servidor recusou o usuário ou a senha de e-mail.' +
                (' No Gmail é preciso usar uma "senha de app" (verificação em duas etapas), não a senha normal.'
                 if gmail else ' Confira SMTP_USUARIO e SMTP_SENHA.'))
    if isinstance(e, smtplib.SMTPSenderRefused):
        return 'o servidor recusou o remetente. Use em SMTP_REMETENTE o mesmo endereço de SMTP_USUARIO.'
    if isinstance(e, smtplib.SMTPRecipientsRefused):
        return 'o servidor recusou o endereço de destino. Confira o e-mail cadastrado.'
    if isinstance(e, (socket.gaierror,)):
        return f'não foi possível encontrar o servidor "{host}". Confira SMTP_HOST e a conexão com a internet.'
    if isinstance(e, (TimeoutError, socket.timeout)):
        return (f'o servidor {host}:{porta} não respondeu a tempo. Confira SMTP_HOST/SMTP_PORT e se o firewall '
                f'ou o antivírus liberam essa porta.')
    if isinstance(e, ConnectionRefusedError):
        return f'conexão recusada em {host}:{porta}. Confira SMTP_HOST e SMTP_PORT (587 = STARTTLS, 465 = SSL).'
    if isinstance(e, ssl.SSLError):
        return (f'falha de conexão segura com {host}:{porta}. Use a porta 587 (STARTTLS) ou 465 (SSL); '
                f'antivírus que inspeciona HTTPS/SMTP também pode causar isso.')
    if isinstance(e, smtplib.SMTPNotSupportedError):
        return 'o servidor não aceita a conexão segura (STARTTLS) ou o login nessa porta. Tente a porta 465.'
    if isinstance(e, smtplib.SMTPServerDisconnected):
        return 'o servidor encerrou a conexão. Confira a porta (587 = STARTTLS, 465 = SSL).'
    return f'{type(e).__name__}: {e}'


class Correio:
    def __init__(self, pasta_local: str | Path):
        self.pasta_local = Path(pasta_local)
        self.host = os.environ.get('SMTP_HOST', '').strip()
        try:
            self.porta = int(os.environ.get('SMTP_PORT', '587') or 587)
        except ValueError:
            self.porta = 587
        self.usuario = os.environ.get('SMTP_USUARIO', '').strip()
        self.senha = os.environ.get('SMTP_SENHA', '')
        if 'gmail' in self.host.lower():
            self.senha = self.senha.replace(' ', '')  # a senha de app é mostrada em blocos de 4 letras
        self.remetente = os.environ.get('SMTP_REMETENTE', '').strip() or self.usuario or 'escala@localhost'
        self.ultimo_erro = ''  # motivo da última falha de envio (vazio = último envio deu certo)
        # em HTTPS (produção): não grava .eml com tokens no disco (a menos que ESCALA_GRAVA_EMAILS=1)
        url = (os.environ.get('ESCALA_URL') or '').strip().lower()
        padrao = '0' if url.startswith('https://') else '1'
        self.grava_falhas = os.environ.get('ESCALA_GRAVA_EMAILS', padrao) == '1'

    @property
    def configurado(self) -> bool:
        # host + usuário + senha: só host faria o envio falhar na autenticação
        return bool(self.host and self.usuario and self.senha)

    def _monta(self, para: str, assunto: str, texto: str, cte: str | None = None) -> EmailMessage:
        msg = EmailMessage()
        msg['From'] = formataddr(('Gerador de Escala de Folga', self.remetente))
        msg['To'] = para
        msg['Subject'] = assunto
        msg['Message-ID'] = make_msgid()
        msg.set_content(texto, cte=cte) if cte else msg.set_content(texto)
        return msg

    def _grava_local(self, para: str, assunto: str, texto: str) -> Path | None:
        """Cópia legível em dados/emails (dev). Usa 8bit para o link não quebrar em quoted-printable."""
        if not self.grava_falhas:
            return None
        self.pasta_local.mkdir(parents=True, exist_ok=True)
        arq = self.pasta_local / f'{time.strftime("%Y%m%d-%H%M%S")}-{time.time_ns() % 10**9:09d}.eml'
        arq.write_bytes(bytes(self._monta(para, assunto, texto, cte='8bit')))
        return arq

    def enviar(self, para: str, assunto: str, texto: str) -> bool:
        msg = self._monta(para, assunto, texto)
        if not self.configurado:
            falta = []
            if not self.host:
                falta.append('SMTP_HOST')
            if not self.usuario:
                falta.append('SMTP_USUARIO')
            if not self.senha:
                falta.append('SMTP_SENHA')
            self.ultimo_erro = 'envio de e-mail não configurado (falta ' + ', '.join(falta) + ')'
            arq = self._grava_local(para, assunto, texto)
            if arq:
                log.warning('SMTP não configurado: e-mail para %s gravado localmente (token omitido do log)', para)
            else:
                log.warning('SMTP não configurado: e-mail para %s NÃO enviado e NÃO gravado '
                            '(produção sem ESCALA_GRAVA_EMAILS)', para)
            return False
        try:
            contexto = ssl.create_default_context()
            if self.porta == 465:
                with smtplib.SMTP_SSL(self.host, self.porta, context=contexto, timeout=20) as s:
                    self._autentica_e_envia(s, msg)
            else:
                with smtplib.SMTP(self.host, self.porta, timeout=20) as s:
                    s.ehlo()
                    s.starttls(context=contexto)
                    s.ehlo()
                    self._autentica_e_envia(s, msg)
            self.ultimo_erro = ''
            log.info('E-mail enviado para %s (%s)', para, assunto)
            return True
        except (smtplib.SMTPException, OSError) as e:
            self.ultimo_erro = explica_erro(e, self.host, self.porta)
            log.error('Falha ao enviar e-mail para %s: %s [%s]', para, self.ultimo_erro, type(e).__name__)
            arq = self._grava_local(para, assunto, texto)
            if arq:
                log.warning('E-mail para %s gravado localmente após falha SMTP (token omitido do log)', para)
            return False

    def _autentica_e_envia(self, s: smtplib.SMTP, msg: EmailMessage) -> None:
        if self.usuario:
            s.login(self.usuario, self.senha)
        s.send_message(msg)
