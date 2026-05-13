#!/usr/bin/env python3
"""
RTK Base Station - Transmite RTCM3 por TCP (USB + WiFi)
Con manejo robusto de conexiones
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
GPS_RECONNECT_INTERVAL = 3.0  # segundos entre intentos de reconexión GPS
# =======================================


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
        
        # Conectar al GPS
        self.connect_gps()
        
        # Crear servidor TCP
        self.server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.server.bind(('0.0.0.0', TCP_PORT))
        self.server.listen(5)
        print(f"[BASE] Servidor TCP activo en puerto {TCP_PORT}")
    
    def connect_gps(self):
        """Conecta al GPS con reintentos"""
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
        """Maneja conexión de un rover con keepalive"""
        print(f"[BASE] ✓ Rover conectado: {addr}")
        
        # Habilitar TCP keepalive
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
    
    def send_to_clients(self, data):
        """Envía datos a todos los clientes de forma segura"""
        if not data:
            return 0
        
        bytes_sent = 0
        with self.lock:
            dead_clients = []
            for client in self.clients:
                try:
                    client.sendall(data)  # sendall es más confiable que send
                    bytes_sent += len(data)
                except (ConnectionResetError, BrokenPipeError, ConnectionAbortedError, OSError):
                    dead_clients.append(client)
                except Exception as e:
                    print(f"[BASE] Error enviando a cliente: {e}")
                    dead_clients.append(client)
            
            for client in dead_clients:
                try:
                    self.clients.remove(client)
                    client.close()
                except:
                    pass
        
        return bytes_sent
    
    def broadcast_rtcm(self):
        """Lee RTCM del GPS y lo envía a todos los rovers con reconexión GPS"""
        last_report = time.time()
        last_gps_data = time.time()
        
        while self.running:
            # Verificar conexión GPS
            if not self.gps_connected:
                if self.connect_gps():
                    last_gps_data = time.time()
                else:
                    time.sleep(GPS_RECONNECT_INTERVAL)
                    continue
            
            try:
                # Leer datos del GPS
                if self.ser.in_waiting:
                    data = self.ser.read(self.ser.in_waiting)
                    last_gps_data = time.time()
                    
                    if len(data) > 0:
                        if data[0] == 0xD3:
                            self.rtcm_count += 1
                        else:
                            self.other_count += 1
                        
                        # Enviar a clientes
                        sent = self.send_to_clients(data)
                        self.total_bytes_sent += sent
                
                # Verificar si GPS dejó de enviar datos (posible desconexión)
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
        print("[BASE] Esperando Survey-In... (puede tomar ~5 min)")
        print("[BASE] Presiona Ctrl+C para detener")
        print("-" * 50)
        
        try:
            self.broadcast_rtcm()
        except KeyboardInterrupt:
            print("\n[BASE] Deteniendo...")
            self.running = False
            
            # Cerrar todo limpiamente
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