#!/usr/bin/env python3
"""
RTK Base Station - Transmite RTCM3 por TCP (USB + WiFi)
Con reinicio automático de Survey-In al iniciar
Y manejo robusto de conexiones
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
GPS_RECONNECT_INTERVAL = 3.0
# =======================================


def build_ubx_tmode3(mode, duration=0, accuracy=0):
    """Construye mensaje UBX-CFG-TMODE3"""
    acc_limit = int(accuracy * 10000)
    
    payload = bytearray(40)
    payload[0] = 0x00
    payload[1] = 0x00
    payload[2] = mode
    payload[3] = 0x00
    
    payload[24] = duration & 0xFF
    payload[25] = (duration >> 8) & 0xFF
    payload[26] = (duration >> 16) & 0xFF
    payload[27] = (duration >> 24) & 0xFF
    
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
    
    ser.reset_input_buffer()
    
    print("[BASE] Paso 1: Desactivando modo actual...")
    msg_disable = build_ubx_tmode3(mode=0)
    ser.write(msg_disable)
    time.sleep(1.0)
    
    if ser.in_waiting:
        resp = ser.read(ser.in_waiting)
        if b'\xb5\x62\x05\x01' in resp:
            print("[BASE] ✓ Modo desactivado")
        else:
            print(f"[BASE] Respuesta: {resp.hex()}")
    
    print("[BASE] Paso 2: Activando Survey-In...")
    msg_enable = build_ubx_tmode3(
        mode=1, 
        duration=SURVEY_IN_DURATION, 
        accuracy=SURVEY_IN_ACCURACY
    )
    ser.write(msg_enable)
    time.sleep(1.0)
    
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
        self.ser = None
        self.gps_connected = False
        self.total_bytes_sent = 0
        self.client_count_total = 0
        
        # Conectar al GPS y reiniciar Survey-In (solo al inicio)
        if self.connect_gps():
            restart_survey_in(self.ser)
        else:
            print("[BASE] ⚠️ No se pudo conectar al GPS - reintentando en el loop...")
        
        # Crear servidor TCP
        self.server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.server.bind(('0.0.0.0', TCP_PORT))
        self.server.listen(5)
        print(f"[BASE] Servidor TCP activo en puerto {TCP_PORT}")
    
    def connect_gps(self):
        """Conecta al GPS"""
        if self.ser:
            try:
                self.ser.close()
            except:
                pass
        
        print(f"[BASE] Conectando a GPS {GPS_PORT}...")
        try:
            self.ser = serial.Serial(GPS_PORT, GPS_BAUD, timeout=1)
            self.gps_connected = True
            print(f"[BASE] ✓ GPS conectado a {GPS_PORT} @ {GPS_BAUD}")
            return True
        except Exception as e:
            print(f"[BASE] ✗ Error GPS: {e}")
            self.gps_connected = False
            return False
    
    def handle_client(self, conn, addr):
        """Maneja conexión de un rover"""
        print(f"[BASE] ✓ Rover conectado: {addr}")
        
        try:
            conn.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
            try:
                conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPIDLE, 5)
                conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPINTVL, 2)
                conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPCNT, 3)
            except:
                pass
        except:
            pass
        
        with self.lock:
            self.clients.append(conn)
            self.client_count_total += 1
        
        try:
            while self.running:
                try:
                    conn.settimeout(1.0)
                    data = conn.recv(1024)
                    if not data:
                        break
                except socket.timeout:
                    continue
                except (ConnectionResetError, BrokenPipeError, ConnectionAbortedError):
                    break
                except:
                    break
        finally:
            with self.lock:
                if conn in self.clients:
                    self.clients.remove(conn)
            print(f"[BASE] ✗ Rover desconectado: {addr}")
            try:
                conn.close()
            except:
                pass
    
    def accept_clients(self):
        """Acepta nuevas conexiones"""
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
    
    def send_to_clients(self, data):
        """Envía datos a todos los clientes"""
        if not data:
            return 0
        
        bytes_sent = 0
        with self.lock:
            dead_clients = []
            for client in self.clients:
                try:
                    client.sendall(data)
                    bytes_sent += len(data)
                except (ConnectionResetError, BrokenPipeError, ConnectionAbortedError, OSError):
                    dead_clients.append(client)
                except Exception as e:
                    print(f"[BASE] Error enviando: {e}")
                    dead_clients.append(client)
            
            for client in dead_clients:
                try:
                    self.clients.remove(client)
                    client.close()
                except:
                    pass
        
        return bytes_sent
    
    def broadcast_rtcm(self):
        """Lee RTCM del GPS y lo envía"""
        last_report = time.time()
        last_gps_data = time.time()
        reconnect_count = 0
        
        while self.running:
            # Verificar conexión GPS
            if not self.gps_connected:
                if self.connect_gps():
                    reconnect_count += 1
                    last_gps_data = time.time()
                    print(f"[BASE] GPS reconectado (#{reconnect_count}) - Survey-In continúa")
                else:
                    time.sleep(GPS_RECONNECT_INTERVAL)
                    continue
            
            try:
                if self.ser.in_waiting:
                    data = self.ser.read(self.ser.in_waiting)
                    last_gps_data = time.time()
                    
                    if len(data) > 0:
                        if data[0] == 0xD3:
                            self.rtcm_count += 1
                        else:
                            self.other_count += 1
                        
                        sent = self.send_to_clients(data)
                        self.total_bytes_sent += sent
                
                # Timeout GPS
                if time.time() - last_gps_data > 10.0:
                    print("[BASE] ⚠️ GPS sin datos por 10s - verificando conexión...")
                    self.gps_connected = False
                    continue
                
                # Reporte cada 5 segundos
                if time.time() - last_report > 5:
                    with self.lock:
                        n_clients = len(self.clients)
                    
                    if self.rtcm_count > 0:
                        status = "✓ RTCM OK"
                    elif self.other_count > 0:
                        status = "⏳ Survey-In en progreso..."
                    else:
                        status = "⚠️ Sin datos"
                    
                    gps_str = "✓" if self.gps_connected else "✗"
                    print(f"[BASE] GPS:{gps_str} | Rovers: {n_clients} | Enviado: {self.total_bytes_sent/1024:.1f} KB | {status}")
                    
                    last_report = time.time()
                    self.rtcm_count = 0
                    self.other_count = 0
                
                time.sleep(0.01)
                
            except serial.SerialException as e:
                print(f"[BASE] ✗ Error serial GPS: {e} - reconectando...")
                self.gps_connected = False
            except OSError as e:
                print(f"[BASE] ✗ Error OS GPS: {e} - reconectando...")
                self.gps_connected = False
            except Exception as e:
                print(f"[ERROR] Broadcast: {e}")
                time.sleep(1)
    
    def run(self):
        """Ejecuta la base station"""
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
            
            with self.lock:
                for client in self.clients:
                    try:
                        client.close()
                    except:
                        pass
            
            if self.ser:
                try:
                    self.ser.close()
                except:
                    pass
            
            try:
                self.server.close()
            except:
                pass
            
            print(f"[BASE] Total rovers atendidos: {self.client_count_total}")
            print(f"[BASE] Total enviado: {self.total_bytes_sent/1024:.1f} KB")


if __name__ == '__main__':
    base = RTKBase()
    base.run()