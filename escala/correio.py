"""Envio de e-mail por SMTP.

Configuração (variáveis de ambiente):
  SMTP_HOST, SMTP_PORT (587 = STARTTLS, 465 = SSL), SMTP_USUARIO, SMTP_SENHA, SMTP_REMETENTE
Sem SMTP_HOST, a mensagem é gravada em dados/emails/*.eml e o aviso sai no log do servidor (uso local).
"""
from __future__ import annotations

import logging
import os
import smtplib
import ssl
import time
from email.message import EmailMessage
from email.utils import formataddr, make_msgid
from pathlib import Path

log = logging.getLogger('escala.correio')


class Correio:
    def __init__(self, pasta_local: str | Path):
        self.pasta_local = Path(pasta_local)
        self.host = os.environ.get('SMTP_HOST', '').strip()
        self.porta = int(os.environ.get('SMTP_PORT', '587'))
        self.usuario = os.environ.get('SMTP_USUARIO', '')
        self.senha = os.environ.get('SMTP_SENHA', '')
        self.remetente = os.environ.get('SMTP_REMETENTE', '') or self.usuario or 'escala@localhost'

    @property
    def configurado(self) -> bool:
        return bool(self.host)

    def enviar(self, para: str, assunto: str, texto: str) -> bool:
        msg = EmailMessage()
        msg['From'] = formataddr(('Gerador de Escala de Folga', self.remetente))
        msg['To'] = para
        msg['Subject'] = assunto
        msg['Message-ID'] = make_msgid()
        msg.set_content(texto)
        if not self.configurado:
            self.pasta_local.mkdir(parents=True, exist_ok=True)
            arq = self.pasta_local / f'{time.strftime("%Y%m%d-%H%M%S")}-{time.time_ns() % 10**9:09d}.eml'  # cresce dentro do segundo: a ordem dos nomes é a ordem de envio
            arq.write_bytes(bytes(msg))
            log.warning('SMTP não configurado: e-mail para %s gravado em %s', para, arq)
            return False
        try:
            contexto = ssl.create_default_context()
            if self.porta == 465:
                with smtplib.SMTP_SSL(self.host, self.porta, context=contexto, timeout=20) as s:
                    self._autentica_e_envia(s, msg)
            else:
                with smtplib.SMTP(self.host, self.porta, timeout=20) as s:
                    s.starttls(context=contexto)
                    self._autentica_e_envia(s, msg)
            return True
        except (smtplib.SMTPException, OSError):
            log.exception('Falha ao enviar e-mail para %s', para)
            return False

    def _autentica_e_envia(self, s: smtplib.SMTP, msg: EmailMessage) -> None:
        if self.usuario:
            s.login(self.usuario, self.senha)
        s.send_message(msg)
