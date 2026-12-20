"""Builds the PDF ticket in memory with ReportLab."""
from io import BytesIO
from xml.sax.saxutils import escape

from django.conf import settings
from django.urls import reverse
from django.utils import timezone
from reportlab.graphics.barcode.qr import QrCodeWidget
from reportlab.graphics.shapes import Drawing
from reportlab.lib import colors
from reportlab.lib.pagesizes import A5
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle


def verification_url(booking):
    return settings.SITE_URL.rstrip("/") + reverse("verify_ticket", args=[booking.verification_token])


def ticket_details(booking):
    """Everything printed on the ticket, as (label, value) pairs."""
    show = booking.show
    movie = show.movie
    theater = show.screen.theater
    # Very old bookings were saved before the paid amount was stored (amount 0): use the show price for those.
    amount = booking.amount or show.price * booking.seat_count
    return [
        ("Movie", movie.title),
        ("Language", movie.language.name),
        ("Genre", ", ".join(g.name for g in movie.genres.all())),
        ("Theater", f"{theater.name}, {theater.city.name}"),
        ("Screen", show.screen.name),
        ("Show timing", timezone.localtime(show.start_time).strftime("%a %d %b %Y, %I:%M %p")),
        ("Seats", ", ".join(seat.label for seat in booking.seats.all())),
        ("Booking ID", booking.reference),
        ("Payment reference", booking.payment_reference),
        ("Amount", f"Rs. {amount:.2f}"),
        ("Booked by", booking.user.username),
    ]


def cancellation_note(booking):
    """The cancellation rule, with the exact time for this booking."""
    deadline = timezone.localtime(booking.cancel_deadline).strftime("%a %d %b %Y, %I:%M %p")
    return (
        f"Cancellation is possible up to {settings.CANCELLATION_CUTOFF_MINUTES} minutes before the show starts "
        f"(until {deadline}). Cancel in My bookings on the website; the money goes back to your original payment method."
    )


def qr_drawing(text, size):
    widget = QrCodeWidget(text)
    left, bottom, right, top = widget.getBounds()
    drawing = Drawing(size, size, transform=[size / (right - left), 0, 0, size / (top - bottom), 0, 0])
    drawing.add(widget)
    drawing.hAlign = "CENTER"
    return drawing


BRAND = colors.HexColor("#4a2f85")
SOFT = colors.HexColor("#f1edf8")


def build_ticket_pdf(booking):
    """A branded A5 ticket: header band, big movie title, details on the left, QR code on the right."""
    styles = getSampleStyleSheet()
    label = ParagraphStyle("label", parent=styles["Normal"], fontSize=7.5, textColor=colors.HexColor("#666666"), leading=9)
    value = ParagraphStyle("value", parent=styles["Normal"], fontSize=10, leading=12, spaceAfter=4)
    title = ParagraphStyle("title", parent=styles["Title"], fontSize=19, leading=22, alignment=0, textColor=BRAND, spaceAfter=2)
    band = ParagraphStyle("band", parent=styles["Normal"], fontSize=14, textColor=colors.white, leading=18)
    small = ParagraphStyle("small", parent=styles["Normal"], fontSize=8, leading=10, alignment=1, textColor=colors.HexColor("#555555"))

    buffer = BytesIO()
    document = SimpleDocTemplate(
        buffer, pagesize=A5, title=f"Ticket {booking.reference}",
        leftMargin=10 * mm, rightMargin=10 * mm, topMargin=10 * mm, bottomMargin=10 * mm,
    )
    details = ticket_details(booking)
    movie_title = details[0][1]
    fields = []
    for name, text in details[1:]:
        fields.append(Paragraph(name.upper(), label))
        fields.append(Paragraph(escape(text) or "-", value))

    header = Table(
        [[Paragraph(f"<b>{escape(settings.SITE_NAME)}</b>", band), Paragraph("<b>E-TICKET</b>", ParagraphStyle("r", parent=band, alignment=2))]],
        colWidths=[64 * mm, 64 * mm],
    )
    header.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), BRAND), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 7), ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
        ("LEFTPADDING", (0, 0), (0, 0), 8), ("RIGHTPADDING", (-1, 0), (-1, 0), 8),
    ]))
    qr = [qr_drawing(verification_url(booking), 38 * mm), Spacer(1, 2 * mm), Paragraph("Scan at the entrance", small)]
    body = Table([[fields, qr]], colWidths=[82 * mm, 46 * mm])
    body.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"), ("BACKGROUND", (0, 0), (-1, -1), SOFT),
        ("BOX", (0, 0), (-1, -1), 0.6, BRAND), ("LEFTPADDING", (0, 0), (-1, -1), 8), ("TOPPADDING", (0, 0), (-1, -1), 8),
    ]))
    document.build([
        header,
        Spacer(1, 4 * mm),
        Paragraph(escape(movie_title), title),
        Spacer(1, 2 * mm),
        body,
        Spacer(1, 4 * mm),
        Paragraph(escape(cancellation_note(booking)), small),
        Spacer(1, 2 * mm),
        Paragraph("Valid for one entry. Please arrive 15 minutes before the show. This ticket cannot be exchanged.", small),
    ])
    return buffer.getvalue()
