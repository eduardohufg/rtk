#!/usr/bin/env python3
"""
RTK Base Station - Transmite RTCM3 por TCP (USB + WiFi)
Con reinicio automático de Survey-In al iniciar
"""

import serial
import socket
import threading
import time
import sys

# ============ CONFIGURACIÓN ============
GPS_PORT = '/dev/ttyACM0'
GPS_BAUD = 9600
TCP_PORT = 5015
SURVEY_IN_DURATION = 300   # segundos (5 min)
SURVEY_IN_ACCURACY = 2.0   # metros
# =======================================


def build_ubx_tmode3(mode, duration=0, accuracy=0):
    """Construye mensaje UBX-CFG-TMODE3"""
    acc_limit = int(accuracy * 10000)  # convertir a 0.1mm
    
    payload = bytearray(40)
    payload[0] = 0x00  # version
    payload[1] = 0x00  # reserved
    payload[2] = mode  # mode: 0=disabled, 1=survey-in
    payload[3] = 0x00
    
    # svinMinDur
    payload[24] = duration & 0xFF
    payload[25] = (duration >> 8) & 0xFF
    payload[26] = (duration >> 16) & 0xFF
    payload[27] = (duration >> 24) & 0xFF
    
    # svinAccLimit
    payload[28] = acc_limit & 0xFF
    payload[29] = (acc_limit >> 8) & 0xFF
    payload[30] = (acc_limit >> 16) & 0xFF
    payload[31] = (acc_limit >> 24) & 0xFF
    
    msg_class = 0x06
    msg_id = 0x71
    length = len(payload)
    
    header = bytes([0xB5, 0x62, msg_class, msg_id, length & 0xFF, (length >> 8) & 0xFF])
    
    ck_a = 0
    ck_b = 0
    for b in [msg_class, msg_id, length & 0xFF, (length >> 8) & 0xFF] + list(payload):
        ck_a = (ck_a + b) & 0xFF
        ck_b = (ck_b + ck_a) & 0xFF
    
    return header + bytes(payload) + bytes([ck_a, ck_b])


def restart_survey_in(ser):
    """Reinicia el Survey-In"""
    print("[BASE] Reiniciando Survey-In...")
    
    # Limpiar buffer
    ser.reset_input_buffer()
    
    # Paso 1: Desactivar (mode=0)
    print("[BASE] Paso 1: Desactivando modo actual...")
    msg_disable = build_ubx_tmode3(mode=0)
    ser.write(msg_disable)
    time.sleep(1.0)  # Esperar que procese
    
    # Leer respuesta
    if ser.in_waiting:
        resp = ser.read(ser.in_waiting)
        if b'\xb5\x62\x05\x01' in resp:
            print("[BASE] ✓ Modo desactivado")
        else:
            print(f"[BASE] Respuesta: {resp.hex()}")
    
    # Paso 2: Activar Survey-In (mode=1)
    print("[BASE] Paso 2: Activando Survey-In...")
    msg_enable = build_ubx_tmode3(
        mode=1, 
        duration=SURVEY_IN_DURATION, 
        accuracy=SURVEY_IN_ACCURACY
    )
    ser.write(msg_enable)
    time.sleep(1.0)
    
    # Leer respuesta
    if ser.in_waiting:
        resp = ser.read(ser.in_waiting)
        if b'\xb5\x62\x05\x01' in resp:
            print("[BASE] ✓ Survey-In activado")
        else:
            print(f"[BASE] Respuesta: {resp.hex()}")
    
    print(f"[BASE] Survey-In configurado: {SURVEY_IN_DURATION}s, {SURVEY_IN_ACCURACY}m")


class RTKBase:
    def __init__(self):
        self.clients = []
        self.lock = threading.Lock()
        self.running = True
        self.rtcm_count = 0
        self.other_count = 0
        
        print(f"[BASE] Conectando a {GPS_PORT}...")
        try:
            self.ser = serial.Serial(GPS_PORT, GPS_BAUD, timeout=1)
            print(f"[BASE] GPS conectado a {GPS_PORT} @ {GPS_BAUD}")
        except Exception as e:
            print(f"[ERROR] No se pudo conectar al GPS: {e}")
            sys.exit(1)
        
        # Reiniciar Survey-In
        restart_survey_in(self.ser)
        
        self.server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.server.bind(('0.0.0.0', TCP_PORT))
        self.server.listen(5)
        print(f"[BASE] Servidor TCP activo en puerto {TCP_PORT}")
        
    def handle_client(self, conn, addr):
        print(f"[BASE] ✓ Rover conectado: {addr}")
        with self.lock:
            self.clients.append(conn)
        
        try:
            while self.running:
                try:
                    conn.settimeout(1.0)
                    data = conn.recv(1024)
                    if not data:
                        break
                except socket.timeout:
                    continue
                except:
                    break
        finally:
            with self.lock:
                if conn in self.clients:
                    self.clients.remove(conn)
            print(f"[BASE] ✗ Rover desconectado: {addr}")
            conn.close()
    
    def accept_clients(self):
        while self.running:
            try:
                self.server.settimeout(1.0)
                conn, addr = self.server.accept()
                thread = threading.Thread(target=self.handle_client, args=(conn, addr))
                thread.daemon = True
                thread.start()
            except socket.timeout:
                continue
            except Exception as e:
                if self.running:
                    print(f"[ERROR] Accept: {e}")
    
    def broadcast_rtcm(self):
        bytes_sent = 0
        last_report = time.time()
        
        while self.running:
            try:
                if self.ser.in_waiting:
                    data = self.ser.read(self.ser.in_waiting)
                    
                    if len(data) > 0:
                        if data[0] == 0xD3:
                            self.rtcm_count += 1
                        else:
                            self.other_count += 1
                    
                    with self.lock:
                        dead_clients = []
                        for client in self.clients:
                            try:
                                client.send(data)
                                bytes_sent += len(data)
                            except:
                                dead_clients.append(client)
                        
                        for client in dead_clients:
                            self.clients.remove(client)
                
                if time.time() - last_report > 5:
                    with self.lock:
                        n_clients = len(self.clients)
                    
                    if self.rtcm_count > 0:
                        status = "✓ RTCM OK"
                    elif self.other_count > 0:
                        status = "⏳ Survey-In en progreso..."
                    else:
                        status = "⚠️ Sin datos"
                    
                    print(f"[BASE] Rovers: {n_clients} | Enviado: {bytes_sent/1024:.1f} KB | {status}")
                    last_report = time.time()
                    self.rtcm_count = 0
                    self.other_count = 0
                
                time.sleep(0.01)
                
            except Exception as e:
                print(f"[ERROR] Broadcast: {e}")
    
    def run(self):
        accept_thread = threading.Thread(target=self.accept_clients)
        accept_thread.daemon = True
        accept_thread.start()
        
        print("-" * 50)
        print(f"[BASE] Survey-In iniciado ({SURVEY_IN_DURATION}s, {SURVEY_IN_ACCURACY}m)")
        print("[BASE] Presiona Ctrl+C para detener")
        print("-" * 50)
        
        try:
            self.broadcast_rtcm()
        except KeyboardInterrupt:
            print("\n[BASE] Deteniendo...")
            self.running = False
            self.ser.close()
            self.server.close()

if __name__ == '__main__':
    base = RTKBase()
    base.run()
