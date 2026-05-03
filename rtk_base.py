#!/usr/bin/env python3
"""
RTK Base Station - Transmite RTCM3 por TCP (USB + WiFi)
Ejecutar en la laptop/PC donde está conectado el ZED-F9P base
"""

import serial
import socket
import threading
import time
import sys

# ============ CONFIGURACIÓN ============
GPS_PORT = '/dev/ttyACM0'  # Puerto USB del ZED-F9P base
GPS_BAUD = 9600          # Baudrate (puede ser 9600 si no cambiaste)
TCP_PORT = 5015            # Puerto TCP para rovers
# =======================================

class RTKBase:
    def __init__(self):
        self.clients = []
        self.lock = threading.Lock()
        self.running = True
        self.rtcm_count = 0
        self.other_count = 0
        
        # Conectar al GPS
        print(f"[BASE] Conectando a {GPS_PORT}...")
        try:
            self.ser = serial.Serial(GPS_PORT, GPS_BAUD, timeout=1)
            print(f"[BASE] GPS conectado a {GPS_PORT} @ {GPS_BAUD}")
        except Exception as e:
            print(f"[ERROR] No se pudo conectar al GPS: {e}")
            sys.exit(1)
        
        # Crear servidor TCP
        self.server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.server.bind(('0.0.0.0', TCP_PORT))
        self.server.listen(5)
        print(f"[BASE] Servidor TCP activo en puerto {TCP_PORT}")
        
    def handle_client(self, conn, addr):
        """Maneja conexión de un rover"""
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
        """Acepta nuevas conexiones de rovers"""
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
        """Lee RTCM del GPS y lo envía a todos los rovers"""
        bytes_sent = 0
        last_report = time.time()
        
        while self.running:
            try:
                # Leer datos del GPS
                if self.ser.in_waiting:
                    data = self.ser.read(self.ser.in_waiting)
                    
                    # Verificar tipo de datos
                    if len(data) > 0:
                        if data[0] == 0xD3:  # RTCM
                            self.rtcm_count += 1
                        else:
                            self.other_count += 1
                    
                    # Enviar a todos los clientes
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
                
                # Reporte cada 5 segundos
                if time.time() - last_report > 5:
                    with self.lock:
                        n_clients = len(self.clients)
                    
                    if self.rtcm_count > 0:
                        status = "✓ RTCM OK"
                    elif self.other_count > 0:
                        status = "⚠️ Solo UBX/NMEA (configurar RTCM en USB)"
                    else:
                        status = "⚠️ Sin datos"
                    
                    print(f"[BASE] Rovers: {n_clients} | Enviado: {bytes_sent/1024:.1f} KB | {status}")
                    last_report = time.time()
                    self.rtcm_count = 0
                    self.other_count = 0
                
                time.sleep(0.01)
                
            except Exception as e:
                print(f"[ERROR] Broadcast: {e}")
                time.sleep(1)
    
    def run(self):
        """Ejecuta la base station"""
        accept_thread = threading.Thread(target=self.accept_clients)
        accept_thread.daemon = True
        accept_thread.start()
        
        print("-" * 50)
        print("[BASE] Esperando Survey-In... (puede tomar ~5 min)")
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