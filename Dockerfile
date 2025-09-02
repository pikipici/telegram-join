
FROM python:3.11-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r requirements.txt
COPY . /app
ENV IMAGE_PATH="assets/welcome.png"
ENV CAPTION="Halo! 👋 Selamat datang. Tekan tombol di bawah untuk bergabung."
ENV PAYMENT_INFO="Untuk bergabung ke grup berbayar:\n\n1) Transfer ke: *BCA 123456789 a.n. Contoh* (atau e-wallet)\n2) Nominal: *Rp 50.000* / bulan\n3) Kirim bukti transfer (foto) ke bot ini\n\nSetelah terverifikasi, kamu akan menerima tautan undangan grup."
CMD ["python", "main.py"]
