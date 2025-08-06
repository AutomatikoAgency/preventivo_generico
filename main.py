# main.py
# Applicazione FastAPI universale per generare preventivi PDF
from fastapi import FastAPI, HTTPException, Header
from fastapi.responses import StreamingResponse, HTMLResponse
from pydantic import BaseModel
from typing import List, Optional
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import cm
from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer, PageBreak, Image, HRFlowable
from reportlab.lib.enums import TA_CENTER, TA_RIGHT, TA_LEFT, TA_JUSTIFY
from reportlab.pdfgen import canvas
import io
import traceback
import requests
import base64
from datetime import datetime
import os
import uvicorn

app = FastAPI(
    title="Generatore Preventivi Universale",
    description="Applicazione per generare preventivi professionali personalizzabili in formato PDF",
    version="3.1.0"
)

# --- Modelli Pydantic ---
class VocePreventivo(BaseModel):
    """Singola voce del preventivo"""
    descrizione: str
    pz: Optional[int] = None
    qta: Optional[float] = None
    um: Optional[str] = None
    prezzo: Optional[float] = None

class Posizione(BaseModel):
    """Posizione che contiene più voci"""
    numero: int
    voci: List[VocePreventivo]

class DatiCliente(BaseModel):
    """Dati del cliente - solo nome"""
    nome: str

class Preventivo(BaseModel):
    """Modello principale del preventivo"""
    numero: str
    data: str
    cliente: DatiCliente
    posizioni: List[Posizione]
    iva_percentuale: float = 22.0

class PreventivoInput(BaseModel):
    """Input wrapper per compatibilità"""
    output: Preventivo

class ConfigurazioneAzienda(BaseModel):
    """Configurazione dell'azienda da header"""
    nome: str = "Azienda"
    indirizzo: str = "Via esempio, 1"
    cap_citta: str = "00100 Roma (RM)"
    p_iva: str = "P.Iva: 00000000000"
    telefono: str = "Tel. 00 0000000"
    email: str = "Mail: info@esempio.it"
    sito: str = "Sito: www.esempio.it"
    logo_url: Optional[str] = None
    # NUOVO: Campi per le dimensioni del logo
    logo_width_cm: Optional[float] = 4.5
    logo_height_cm: Optional[float] = 1.5

# --- Funzioni di utilità ---
def parse_company_config(
    company_name: Optional[str] = None,
    company_address: Optional[str] = None,
    company_city: Optional[str] = None,
    company_vat: Optional[str] = None,
    company_phone: Optional[str] = None,
    company_email: Optional[str] = None,
    company_website: Optional[str] = None,
    company_logo: Optional[str] = None,
    # NUOVO: Parametri per le dimensioni del logo
    company_logo_width: Optional[str] = None,
    company_logo_height: Optional[str] = None
) -> ConfigurazioneAzienda:
    """Parse configurazione azienda dai header"""
    try:
        width = float(company_logo_width) if company_logo_width else 4.5
        height = float(company_logo_height) if company_logo_height else 1.5
    except (ValueError, TypeError):
        width = 4.5
        height = 1.5

    return ConfigurazioneAzienda(
        nome=company_name or "Azienda",
        indirizzo=company_address or "Via esempio, 1",
        cap_citta=company_city or "00100 Roma (RM)",
        p_iva=company_vat or "P.Iva: 00000000000",
        telefono=company_phone or "Tel. 00 0000000",
        email=company_email or "Mail: info@esempio.it",
        sito=company_website or "Sito: www.esempio.it",
        logo_url=company_logo,
        logo_width_cm=width,
        logo_height_cm=height
    )

def calcola_totale_voce(voce: VocePreventivo) -> float:
    """Calcola il totale per una singola voce: quantità × prezzo"""
    if voce.prezzo is None:
        return 0.0
    if voce.qta is not None:
        return round(voce.prezzo * voce.qta, 2)
    if voce.pz is not None:
        return round(voce.prezzo * voce.pz, 2)
    return round(voce.prezzo, 2)

def formatta_euro(valore: float) -> str:
    """Formatta un valore in euro con separatori italiani"""
    return f"{valore:,.2f} €".replace(',', 'X').replace('.', ',').replace('X', '.')

def formatta_numero(valore: Optional[float]) -> str:
    """Formatta un numero senza decimali se è intero, altrimenti con decimali"""
    if valore is None:
        return ''
    if valore == int(valore):
        return str(int(valore))
    else:
        return f"{valore:.2f}".replace('.', ',')

def formatta_prezzo_e_um(voce: VocePreventivo) -> tuple:
    """Formatta prezzo e unità di misura"""
    if voce.prezzo is None:
        return '', voce.um if voce.um else ''
    prezzo_str = formatta_euro(voce.prezzo)
    um_str = voce.um if voce.um else ''
    return prezzo_str, um_str

def carica_logo(logo_url: Optional[str], width: float, height: float) -> Optional[Image]:
    """Carica il logo da URL o base64 con dimensioni specificate"""
    if not logo_url:
        return None
    try:
        image_data = None
        if logo_url.startswith('data:image'):
            header, data = logo_url.split(',', 1)
            image_data = io.BytesIO(base64.b64decode(data))
        elif logo_url.startswith('http'):
            response = requests.get(logo_url, timeout=10)
            if response.status_code == 200:
                image_data = io.BytesIO(response.content)

        if image_data:
            # MODIFICATO: Usa le dimensioni passate come argomenti
            return Image(image_data, width=width*cm, height=height*cm, hAlign='LEFT')
        return None
    except Exception as e:
        print(f"Errore caricamento logo: {e}")
        return None

# --- Canvas personalizzato per numerazione pagine ---
class PageNumCanvas(canvas.Canvas):
    """Canvas con numerazione pagine e footer"""
    def __init__(self, *args, **kwargs):
        # CORREZIONE: Rimuovi il parametro 'doc' prima di passare al costruttore parent
        self.company_name = kwargs.pop('company_name', 'Azienda')
        super().__init__(*args, **kwargs)
        self.pages = []

    def showPage(self):
        self.pages.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        page_count = len(self.pages)
        for page in self.pages:
            self.__dict__.update(page)
            if self._pageNumber > 0: # Non disegnare nel frontespizio delle condizioni
                 self.draw_footer(page_count)
            super().showPage()
        super().save()

    def draw_footer(self, page_count):
        self.saveState()
        self.setFont("Helvetica", 8)
        self.setFillColor(colors.grey)
        self.drawString(1.5*cm, 1.25*cm, self.company_name)
        self.drawRightString(A4[0] - 1.5*cm, 1.25*cm, f"Pagina {self._pageNumber} di {page_count}")
        self.restoreState()


# --- Generazione PDF ---
def genera_pdf_preventivo(preventivo: Preventivo, config_azienda: ConfigurazioneAzienda) -> io.BytesIO:
    """Genera il PDF del preventivo"""
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        rightMargin=1.5*cm,
        leftMargin=1.5*cm,
        topMargin=1.5*cm,
        bottomMargin=2.5*cm,
    )

    # --- Definizione colori per un look moderno ---
    COLOR_PRIMARY = colors.HexColor('#0D47A1')
    COLOR_ACCENT = colors.HexColor('#F2F2F2')
    COLOR_TEXT_LIGHT = colors.whitesmoke
    COLOR_TEXT_DARK = colors.HexColor('#333333')

    styles = getSampleStyleSheet()

    # Modifica dello stile 'Normal' esistente
    styles['Normal'].fontName = 'Helvetica'
    styles['Normal'].fontSize = 10
    styles['Normal'].textColor = COLOR_TEXT_DARK
    styles['Normal'].leading = 14

    # Aggiunta stili personalizzati
    styles.add(ParagraphStyle(name='CompanyName', fontName='Helvetica-Bold', fontSize=18, textColor=COLOR_PRIMARY, leading=22))
    styles.add(ParagraphStyle(name='HeaderInfo', fontSize=9, leading=12, textColor=colors.darkgrey))
    # NOTA: Lo stile ClientName non è più necessario, usiamo <b>
    styles.add(ParagraphStyle(name='TableHead', fontName='Helvetica-Bold', fontSize=9, alignment=TA_CENTER, textColor=COLOR_TEXT_LIGHT))
    styles.add(ParagraphStyle(name='TableCell', fontName='Helvetica', fontSize=9, alignment=TA_LEFT, textColor=COLOR_TEXT_DARK))
    styles.add(ParagraphStyle(name='TableCellCenter', parent=styles['TableCell'], alignment=TA_CENTER))
    styles.add(ParagraphStyle(name='TableCellRight', parent=styles['TableCell'], alignment=TA_RIGHT))
    styles.add(ParagraphStyle(name='TotalsLabel', fontName='Helvetica', fontSize=10, alignment=TA_RIGHT))
    styles.add(ParagraphStyle(name='TotalsValue', fontName='Helvetica-Bold', fontSize=10, alignment=TA_RIGHT))
    styles.add(ParagraphStyle(name='FinalTotalLabel', fontName='Helvetica-Bold', fontSize=11, alignment=TA_RIGHT, textColor=COLOR_TEXT_LIGHT))
    styles.add(ParagraphStyle(name='FinalTotalValue', fontName='Helvetica-Bold', fontSize=11, alignment=TA_RIGHT, textColor=COLOR_TEXT_LIGHT))
    styles.add(ParagraphStyle(name='LegalTitle', fontName='Helvetica-Bold', fontSize=9, spaceBefore=12, textColor=COLOR_PRIMARY))
    styles.add(ParagraphStyle(name='LegalBody', fontSize=8, alignment=TA_JUSTIFY, spaceBefore=6, leading=12))

    elements = []

    # --- Intestazione ---
    logo_element = carica_logo(
        config_azienda.logo_url, 
        width=config_azienda.logo_width_cm, 
        height=config_azienda.logo_height_cm
    ) or Paragraph(f"<b>{config_azienda.nome}</b>", styles['CompanyName'])

    company_details = [
        Paragraph(config_azienda.nome, styles['CompanyName']),
        Spacer(1, 0.1*cm),
        Paragraph(f"{config_azienda.indirizzo}, {config_azienda.cap_citta}", styles['HeaderInfo']),
        Paragraph(f"{config_azienda.p_iva} | {config_azienda.telefono}", styles['HeaderInfo']),
        Paragraph(f"<a href='mailto:{config_azienda.email}'>{config_azienda.email}</a> | <a href='{config_azienda.sito}'>{config_azienda.sito}</a>", styles['HeaderInfo']),
    ]

    header_table = Table([[logo_element, company_details]], colWidths=[6*cm, 12*cm], vAlign='TOP')
    elements.append(header_table)
    elements.append(Spacer(1, 1.2*cm))

    # --- Informazioni preventivo e cliente (SEMPLIFICATO) ---
    quote_info = f"""
    Data: {preventivo.data}<br/>
    <b>Preventivo N. {preventivo.numero}</b>
    """
    # Solo il nome del cliente
    client_info = f"""
    Spett.le<br/>
    <b>{preventivo.cliente.nome}</b>
    """
    info_table = Table([[Paragraph(quote_info), Paragraph(client_info)]], colWidths=[9*cm, 9*cm], vAlign='TOP')
    elements.append(info_table)
    elements.append(Spacer(1, 1*cm))

    # --- Testo introduttivo ---
    elements.append(Paragraph("RingraziandoVi per la gentile richiesta, siamo a sottoporre alla Vostra attenzione la nostra migliore offerta:"))
    elements.append(Spacer(1, 0.7*cm))

    # --- Tabella posizioni ---
    subtotale_merce = 0
    for pos in preventivo.posizioni:
        headers = [Paragraph(h, styles['TableHead']) for h in ['Pos.', 'Descrizione', 'Pz', 'Qtà', 'U.M.', 'Prezzo', 'Totale']]
        table_data = [headers]

        totale_posizione = 0
        for i, voce in enumerate(pos.voci):
            pos_num = f"<b>{pos.numero}</b>" if i == 0 else ""
            totale_voce = calcola_totale_voce(voce)
            totale_posizione += totale_voce

            prezzo_str, um_str = formatta_prezzo_e_um(voce)

            row = [
                Paragraph(pos_num, styles['TableCellCenter']),
                Paragraph(voce.descrizione, styles['TableCell']),
                Paragraph(str(voce.pz) if voce.pz is not None else '', styles['TableCellCenter']),
                Paragraph(formatta_numero(voce.qta), styles['TableCellCenter']),
                Paragraph(um_str, styles['TableCellCenter']),
                Paragraph(prezzo_str, styles['TableCellRight']),
                Paragraph(formatta_euro(totale_voce), styles['TableCellRight']),
            ]
            table_data.append(row)

        subtotale_merce += totale_posizione

        table = Table(
            table_data, 
            colWidths=[1*cm, 8.5*cm, 1*cm, 1.5*cm, 1.5*cm, 2.25*cm, 2.25*cm],
            repeatRows=1,
            vAlign='MIDDLE'
        )

        style_cmds = [
            ('VALIGN', (0, 0), (-1, -1), 'TOP'),
            ('BACKGROUND', (0, 0), (-1, 0), COLOR_PRIMARY),
            ('LINEBELOW', (0, 0), (-1, 0), 2, COLOR_PRIMARY),
            ('LINEBELOW', (0, 1), (-1, -1), 0.5, colors.lightgrey),
            ('TOPPADDING', (0, 1), (-1, -1), 6),
            ('BOTTOMPADDING', (0, 1), (-1, -1), 6),
        ]
        for i in range(1, len(table_data)):
            if i % 2 != 0:
                style_cmds.append(('BACKGROUND', (0, i), (-1, i), COLOR_ACCENT))

        table.setStyle(TableStyle(style_cmds))

        elements.append(table)

        totale_pos_formatted = f"<b>{formatta_euro(totale_posizione)}</b>"
        total_pos_table = Table(
            [[Paragraph("<b>Totale Posizione</b>", styles['TableCellRight']), Paragraph(totale_pos_formatted, styles['TableCellRight'])]],
            colWidths=[15.75*cm, 2.25*cm]
        )
        total_pos_table.setStyle(TableStyle([
            ('LINEABOVE', (0, 0), (-1, 0), 1, colors.black),
            ('TOPPADDING', (0,0), (-1,-1), 6)
        ]))

        elements.append(total_pos_table)
        elements.append(Spacer(1, 0.5*cm))

    # --- Totali finali ---
    imponibile = subtotale_merce
    iva = imponibile * (preventivo.iva_percentuale / 100.0)
    totale_finale = imponibile + iva

    summary_data = [
        [Paragraph('Imponibile', styles['TotalsLabel']), Paragraph(formatta_euro(imponibile), styles['TotalsValue'])],
        [Paragraph(f'IVA {preventivo.iva_percentuale:.0f}%', styles['TotalsLabel']), Paragraph(formatta_euro(iva), styles['TotalsValue'])],
        [Paragraph('Totale Preventivo', styles['FinalTotalLabel']), Paragraph(formatta_euro(totale_finale), styles['FinalTotalValue'])]
    ]
    summary_table = Table(summary_data, colWidths=[14*cm, 4*cm])
    summary_table.setStyle(TableStyle([
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('TOPPADDING', (0, 0), (-1, -1), 6),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 6),
        ('BACKGROUND', (0, 2), (-1, 2), COLOR_PRIMARY),
        ('TOPPADDING', (0, 2), (-1, 2), 10),
        ('BOTTOMPADDING', (0, 2), (-1, 2), 10),
        ('LEFTPADDING', (0, 2), (-1, 2), 10),
        ('RIGHTPADDING', (0, 2), (-1, 2), 10),
        ('LINEABOVE', (0, 2), (-1, 2), 1.5, COLOR_PRIMARY),
    ]))
    elements.append(summary_table)
    elements.append(Spacer(1, 2*cm))

    # --- Firma ---
    elements.append(HRFlowable(width="100%", thickness=0.5, color=colors.lightgrey))
    elements.append(Spacer(1, 1*cm))
    elements.append(Paragraph("Timbro e Firma del Cliente per Accettazione", style=styles['Normal']))
    elements.append(Spacer(1, 2*cm))
    signature_line = HRFlowable(width="50%", thickness=1, color=colors.black)
    elements.append(signature_line)

    # --- Aggiunta Pagina Condizioni ---
    elements.append(PageBreak())
    elements.append(Paragraph("Condizioni Generali di Fornitura", styles['CompanyName']))
    elements.append(Spacer(1, 0.5*cm))
    legal_text = [
        ("Validità dell'offerta", "La presente offerta è valida per 30 giorni dalla data di emissione, salvo diversa indicazione."),
        ("Condizioni di pagamento", "Le modalità di pagamento saranno concordate in fase di contratto definitivo."),
        ("Tempi di consegna", "I tempi di consegna sono indicativi e verranno confermati al momento dell'ordine definitivo. Eventuali ritardi dovuti a cause di forza maggiore non saranno imputabili alla nostra azienda."),
        ("Note", "Eventuali opere, materiali o prestazioni non esplicitamente menzionate in questo preventivo sono da considerarsi escluse e verranno quantificate a parte, se richieste."),
        ("Trattamento dei dati personali", "Ai sensi del Regolamento UE n. 679/2016 (GDPR), i dati personali forniti saranno trattati, con e senza l'ausilio di strumenti elettronici, per le finalità connesse all'esecuzione del presente rapporto pre-contrattuale e, in caso di accettazione, contrattuale. Il Titolare del trattamento è {}. Per maggiori informazioni, si prega di consultare la nostra privacy policy.".format(config_azienda.nome)),
    ]
    for title, body in legal_text:
        elements.append(Paragraph(title, styles['LegalTitle']))
        elements.append(Paragraph(body, styles['LegalBody']))
        elements.append(Spacer(1, 0.2*cm))

    # CORREZIONE: Passa il nome dell'azienda come parametro separato
    doc.build(elements, canvasmaker=lambda *args, **kwargs: PageNumCanvas(*args, company_name=config_azienda.nome, **kwargs))
    buffer.seek(0)
    return buffer

# --- Endpoints ---
@app.get("/", response_class=HTMLResponse)
async def home():
    """Pagina principale con interfaccia web (aggiornata con nuovi header)"""
    html_content = """
    <!DOCTYPE html>
    <html lang="it">
    <head>
        <meta charset="UTF-8">
        <meta name="viewport" content="width=device-width, initial-scale=1.0">
        <title>Generatore Preventivi Universale</title>
        <style>
            body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif; max-width: 1200px; margin: 0 auto; padding: 20px; background-color: #f8f9fa; color: #343a40; }
            .header { text-align: center; margin-bottom: 40px; }
            .header h1 { font-size: 2.5em; color: #0D47A1; }
            .card { background: #ffffff; padding: 25px; border-radius: 8px; margin-bottom: 20px; box-shadow: 0 4px 6px rgba(0,0,0,0.05); }
            .btn { background: #0D47A1; color: white; padding: 12px 22px; border: none; border-radius: 5px; cursor: pointer; font-weight: bold; transition: background-color 0.3s; }
            .btn:hover { background: #002f6c; }
            .api-docs { background: #17a2b8; }
            .api-docs:hover { background: #138496; }
            pre { background: #e9ecef; padding: 15px; border-radius: 4px; overflow-x: auto; font-family: 'Courier New', Courier, monospace; font-size: 13px; border: 1px solid #dee2e6;}
            .grid { display: grid; grid-template-columns: 1fr 1fr; gap: 20px; }
            @media (max-width: 768px) { .grid { grid-template-columns: 1fr; } }
            .header-example { background: #e3f2fd; padding: 15px; border-radius: 4px; margin: 10px 0; border-left: 4px solid #0D47A1; }
            code { color: #c7254e; background-color: #f9f2f4; padding: 2px 4px; border-radius: 4px;}
        </style>
    </head>
    <body>
        <div class="header">
            <h1>📄 Generatore Preventivi Universale v3.1</h1>
            <p>Sistema professionale per la generazione di preventivi PDF dal design moderno e personalizzabile via API.</p>
        </div>

        <div class="grid">
            <div class="card">
                <h2>📚 Documentazione API</h2>
                <p>Accedi alla documentazione interattiva Swagger per testare gli endpoint:</p>
                <button class="btn api-docs" onclick="window.open('/docs', '_blank')">Apri Documentazione</button>
            </div>
            <div class="card">
                <h2>🔍 Health Check</h2>
                <p>Verifica lo stato di salute dell'applicazione:</p>
                <button class="btn" onclick="checkHealth()">Verifica Stato</button>
                <div id="health-result" style="margin-top:15px;"></div>
            </div>
        </div>

        <div class="card">
            <h2>🏢 Personalizzazione Azienda via Header</h2>
            <p>Puoi personalizzare i dati dell'azienda e il layout tramite header HTTP nella richiesta POST.</p>
            <div class="header-example">
                <strong>Header disponibili:</strong><br/>
                • <code>X-Company-Name</code>: Nome dell'azienda<br/>
                • <code>X-Company-Address</code>: Indirizzo<br/>
                • <code>X-Company-City</code>: CAP e città<br/>
                • <code>X-Company-Vat</code>: Partita IVA<br/>
                • <code>X-Company-Phone</code>: Telefono<br/>
                • <code>X-Company-Email</code>: Email<br/>
                • <code>X-Company-Website</code>: Sito web<br/>
                • <code>X-Company-Logo</code>: URL del logo o stringa base64<br/>
                • <code>X-Company-Logo-Width-Cm</code>: <strong>(Nuovo)</strong> Larghezza logo in cm (es. <code>4.5</code>)<br/>
                • <code>X-Company-Logo-Height-Cm</code>: <strong>(Nuovo)</strong> Altezza logo in cm (es. <code>1.5</code>)
            </div>
        </div>

        <div class="card">
            <h2>📝 Modello Cliente Semplificato</h2>
            <p><strong>Attenzione:</strong> Questa versione richiede solo il <code>nome</code> del cliente. I campi <code>indirizzo</code>, <code>citta</code> e <code>cantiere</code> sono stati rimossi.</p>
            <div class="header-example">
                <strong>Esempio JSON per il cliente:</strong><br/>
                <pre>{
  "output": {
    "numero": "001/2024",
    "data": "2024-01-15", 
    "cliente": {
      "nome": "Mario Rossi"
    },
    "posizioni": [...],
    "iva_percentuale": 22.0
  }
}</pre>
            </div>
        </div>

        <script>
            async function checkHealth() {
                const resultDiv = document.getElementById('health-result');
                try {
                    const response = await fetch('/health');
                    const data = await response.json();
                    if(response.ok) {
                        resultDiv.innerHTML = `<div style="background: #d4edda; color: #155724; padding: 10px; border-radius: 4px;">✅ Servizio Attivo - ${data.status} (v${data.version})</div>`;
                    } else {
                         resultDiv.innerHTML = `<div style="background: #f8d7da; color: #721c24; padding: 10px; border-radius: 4px;">❌ Errore: ${data.detail}</div>`;
                    }
                } catch (error) {
                    resultDiv.innerHTML = `<div style="background: #f8d7da; color: #721c24; padding: 10px; border-radius: 4px;">❌ Errore di connessione al server.</div>`;
                }
            }
        </script>
    </body>
    </html>
    """
    return HTMLResponse(content=html_content)

@app.post("/genera-preventivo", tags=["Preventivi"])
@app.post("/genera-preventivo/", tags=["Preventivi"])
async def genera_preventivo_endpoint(
    data: PreventivoInput,
    x_company_name: Optional[str] = Header(None, alias="X-Company-Name"),
    x_company_address: Optional[str] = Header(None, alias="X-Company-Address"),
    x_company_city: Optional[str] = Header(None, alias="X-Company-City"),
    x_company_vat: Optional[str] = Header(None, alias="X-Company-Vat"),
    x_company_phone: Optional[str] = Header(None, alias="X-Company-Phone"),
    x_company_email: Optional[str] = Header(None, alias="X-Company-Email"),
    x_company_website: Optional[str] = Header(None, alias="X-Company-Website"),
    x_company_logo: Optional[str] = Header(None, alias="X-Company-Logo"),
    # NUOVO: Header per le dimensioni del logo
    x_company_logo_width_cm: Optional[str] = Header(None, alias="X-Company-Logo-Width-Cm"),
    x_company_logo_height_cm: Optional[str] = Header(None, alias="X-Company-Logo-Height-Cm"),
):
    """Genera un preventivo PDF dai dati JSON forniti e configurazione azienda da header"""
    try:
        preventivo = data.output
        config_azienda = parse_company_config(
            x_company_name, x_company_address, x_company_city,
            x_company_vat, x_company_phone, x_company_email,
            x_company_website, x_company_logo,
            x_company_logo_width_cm, x_company_logo_height_cm
        )

        pdf_buffer = genera_pdf_preventivo(preventivo, config_azienda)
        filename = f"preventivo_{preventivo.numero.replace('/', '-')}.pdf"
        headers = {"Content-Disposition": f"inline; filename=\"{filename}\""}

        return StreamingResponse(pdf_buffer, media_type="application/pdf", headers=headers)

    except Exception as e:
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"Errore nella generazione del PDF: {str(e)}")

@app.get("/health", tags=["Sistema"])
async def health_check():
    """Verifica lo stato dell'applicazione"""
    return {
        "status": "OK",
        "timestamp": datetime.now().isoformat(),
        "version": "3.1.0",
        "service": "Generatore Preventivi Universale"
    }

if __name__ == '__main__':
    port = int(os.getenv("PORT", 8000))
    uvicorn.run(
        "main:app",
        host="0.0.0.0",
        port=port,
        # reload only useful during local dev; disable in prod
    )
