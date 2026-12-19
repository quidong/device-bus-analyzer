// MACS-Bus (Electrolux/AEG-Trockner): frame-genaue Rohdaten für den device-bus-analyzer.
//
// Warum nicht einfach "alle Bytes bis zur Ruhezeit"? Die Pausen zwischen den Bytes eines MACS-Frames sind nicht
// verlässlich kürzer als die Pausen zwischen zwei Frames; eine reine Zeitgrenze zerschneidet lange Frames. Dieser
// Rekorder setzt deshalb Frames anhand der Längenangabe zusammen (C9 DD SS LL <LL Bytes> XX, danach optional der ACK
// 98 XX XX2) und schreibt je Frame (mit seinem ACK) EINEN RAW1-Burst. Bytes, die zu keinem Frame passen, gehen
// unverändert und ungedeutet als eigener Burst raus ("rest"). Nichts wird gesendet, nichts verworfen.
//
// Störungen: Auf dem Bus tauchen kurze Bruchstücke auf, die wie ein Frame-Anfang aussehen (gesehen: C9 22 01 F8, also
// angeblich 248 Byte Nutzdaten). Kommt die Ruhezeit, bevor ein solcher Kandidat vollständig ist, wird nur sein erstes
// Byte als Rest ausgegeben und dahinter neu aufgesetzt, damit die echten Frames, die auf die Störung folgen, einzeln
// erkannt werden (früher ging alles als ein ungedeuteter Burst raus und die HA-Werte verpassten diese Frames).
//
// Puffer: Das Board hängt am Bus und bootet erst, wenn der Trockner eingeschaltet wird. Bis der Sammler verbunden ist und
// das Log abonniert hat, vergehen einige Sekunden; ohne Puffer wären die Logzeilen dieser Zeit verloren (ESPHome schickt
// Logzeilen nur an verbundene Abonnenten). Mit use_buffer(n) sammelt der Rekorder RAW1/HB1 im RAM, solange set_live(false)
// gilt, und flush() schickt sie danach in Originalreihenfolge mit Originalwerten (seq, t_us) nach. Läuft der Puffer über,
// fallen die ältesten Einträge weg; der Sammler sieht das als seq-Lücke.
//
// Format der Zeilen: docs/LOGFORMAT.md (RAW1 / HB1). Dekodiert wird erst im Analyzer; die kleinen Dekoder hier
// (Zustand, Programm) füttern nur Home-Assistant-Sensoren und sind so unsicher wie in spec/macs.yaml markiert.
#pragma once
#include <cstddef>
#include <cstdint>
#include <cstdio>
#include <deque>
#include <string>
#include <vector>

#ifdef MACS_HOST_TEST
#include <cstdarg>
#define ESP_LOGI(tag, fmt, ...) std::printf(fmt "\n", ##__VA_ARGS__)
#else
#include "esphome/core/log.h"
#endif

namespace macs {

static const uint8_t MARKER = 0xC9;
static const uint8_t ACK = 0x98;

struct Counters {
  uint32_t ok = 0;          // Frames mit gültiger Prüfsumme
  uint32_t crc = 0;         // Kandidaten mit falscher Prüfsumme (Resync um ein Byte)
  uint32_t noack = 0;       // gültige Frames ohne ACK
  uint32_t rest = 0;        // Bytes, die keinem Frame zugeordnet werden konnten
};

static inline uint8_t xor_sum(const uint8_t *d, size_t n) {
  uint8_t c = 0;
  for (size_t i = 0; i < n; i++) c ^= d[i];
  return c;
}

class Recorder {
 public:
  Counters c;
  uint32_t seq = 0, bursts = 0, bytes_total = 0;
  // Zuletzt gesehene Werte (nur für HA-Sensoren, Status "assumed", siehe spec/macs.yaml)
  int state = -1;           // 2a/2252 Byte 1: 0b aus, 03 Leerlauf/Ende, 01 bereit, 02 läuft, 04 pausiert, 09 abgebrochen
  int program = -1;         // 22/2a50 Byte 13 (Kurzform beim Einschalten: Byte 1) und 2a/2250: Programmnummer
  int last_command = -1;    // 22/2a51 Byte 1: 60 Start, 61 angewählt, 62 Stopp
  bool inverter_seen = false;  // Verkehr vom Motor-Inverter-Board (0x30) gesehen
  // Werte für Home Assistant (Bedeutung und Status: spec/macs.yaml). -1 = noch nicht gesehen.
  int phase = -1;           // 2a/2252 Byte 2: 01 Trocknen, 02 Abkühlen, 04 Knitterschutz, 00 keine
  int door_raw = -1;        // 2a/2252 Byte 6 (Bit 1 = Tür offen; kurz nach dem Einschalten noch nicht gültig)
  int end_type = -1;        // 2a/2252 Byte 8: gesetzt beim Ende der Trockenphase (70, 50, 40)
  uint32_t state_first_ms = 0;  // Zeitpunkt der ersten Zustandsmeldung nach dem Start der Platine
  int remaining = -1;       // 2a/2256 Layout 00 Bytes 2-3: Restzeit in Minuten wie im Display (ffff = keine)
  int anti_crease = -1;     // 2a/2256 Layout 05 Byte 2: Restzeit des Knitterschutzes in Minuten
  long op_hours_x10 = -1;   // 2a/2256 Layout 03 Bytes 2-3: Betriebsstunden in 0,1 h
  long programmes = -1;     // 2a/2256 Layout 03 Bytes 4-5: Anzahl Programme
  int temperature = -1;     // 22/3012 Byte 7: Temperatur in °C
  int drum_speed = -1;      // 22/3012 Bytes 1-2 (untere 15 Bit): Ist-Drehzahl
  int moisture_a = -1;      // 22/3012 Bytes 14-15: Feuchtemessung Kanal A (Rohwert, 0 = kein Messwert)
  int moisture_b = -1;      // 22/3012 Bytes 16-17: Feuchtemessung Kanal B
  int motor_current = -1;   // 22/3012 Bytes 8-9: Motorstrom (Rohwert, vermutlich mA)
  int motor_power = -1;     // 22/3012 Bytes 10-11: Motorleistung in W (Trommel und Gebläse)
  int dryness = -1;         // 22/2a50 Byte 1: Trockengrad (01 bügeltrocken, 02 schranktrocken, 04 extratrocken, 00 keiner)
  // Tür offen? Nur gültig, wenn die Steuerung schon einige Sekunden meldet und nicht aus ist.
  int door_open(uint32_t now_ms) const {
    if (door_raw < 0 || state == 0x0B || state_first_ms == 0 || (uint32_t)(now_ms - state_first_ms) < 3000) return -1;
    return (door_raw & 0x02) ? 1 : 0;
  }

  // Neue UART-Bytes. now_us32 = micros(), now_ms = millis().
  void on_bytes(const std::vector<uint8_t> &bytes, uint32_t now_us32, uint32_t now_ms) {
    tick_(now_us32);
    last_rx_ms_ = now_ms;
    now_ms_ = now_ms;
    buf_.insert(buf_.end(), bytes.begin(), bytes.end());
    drain_(false);
  }

  // Regelmäßig aufrufen (z. B. alle 20 ms): gibt festhängende Bytes nach 40 ms Ruhe frei.
  void on_idle(uint32_t now_us32, uint32_t now_ms) {
    tick_(now_us32);
    if (!buf_.empty() && (uint32_t)(now_ms - last_rx_ms_) >= 40) drain_(true);
  }

  void heartbeat(uint32_t now_us32, long long epoch) {
    tick_(now_us32);
    Entry e;
    e.hb = true;
    e.seq = seq;
    e.t_us = us64_;
    e.epoch = epoch;
    e.bytes = bytes_total;
    e.bursts = bursts;
    e.cnt = c;
    out_(std::move(e));
  }

  // Puffer einschalten (max. n Einträge, RAW1 und HB1). Danach gilt "nicht live", bis set_live(true) kommt.
  void use_buffer(size_t n) {
    cap_ = n;
    live_ = n == 0;
  }
  // live = ein Log-Abonnent ist verbunden. Wechselt der Zustand auf "nicht live", wird wieder gepuffert.
  void set_live(bool live) { live_ = live || cap_ == 0; }
  bool live() const { return live_; }
  // Bis zu max gepufferte Zeilen ausgeben (nur wenn live). Gibt die Anzahl der ausgegebenen Zeilen zurück.
  size_t flush(size_t max) {
    size_t n = 0;
    while (live_ && n < max && !q_.empty()) {
      print_(q_.front());
      q_.pop_front();
      n++;
    }
    return n;
  }
  size_t buffered() const { return q_.size(); }
  uint32_t dropped = 0;     // wegen vollem Puffer verworfene Einträge

  size_t pending() const { return buf_.size(); }

 private:
  struct Entry {
    bool hb = false;
    uint32_t seq = 0;
    uint64_t t_us = 0, dt = 0;
    long long epoch = 0;
    uint32_t bytes = 0, bursts = 0;
    Counters cnt;
    std::vector<uint8_t> data;
  };
  std::deque<Entry> q_;
  size_t cap_ = 0;
  bool live_ = true;
  std::vector<uint8_t> buf_;
  uint64_t us64_ = 0, prev_burst_us_ = 0;
  uint32_t last_us32_ = 0, last_rx_ms_ = 0, now_ms_ = 0;

  void tick_(uint32_t now32) {          // 32-Bit-Überlauf (alle 71 min) abfangen
    us64_ += (uint32_t)(now32 - last_us32_);
    last_us32_ = now32;
  }

  void emit_(const uint8_t *d, size_t n) {
    if (n == 0) return;
    uint64_t dt = us64_ - prev_burst_us_;
    prev_burst_us_ = us64_;
    seq++;
    bursts++;
    bytes_total += (uint32_t) n;
    Entry e;
    e.seq = seq;
    e.t_us = us64_;
    e.dt = dt;
    e.data.assign(d, d + n);
    out_(std::move(e));
  }

  // Live und nichts im Puffer: sofort schreiben. Sonst hinten anstellen (Reihenfolge bleibt erhalten).
  void out_(Entry &&e) {
    if (live_ && q_.empty()) {
      print_(e);
      return;
    }
    if (cap_ == 0) {          // ohne Puffer (nie konfiguriert) wird immer sofort geschrieben
      print_(e);
      return;
    }
    if (q_.size() >= cap_) {
      q_.pop_front();
      dropped++;
    }
    q_.push_back(std::move(e));
  }

  static void print_(const Entry &e) {
    if (e.hb) {
      ESP_LOGI("dbus_raw", "HB1 seq=%u t_us=%llu epoch=%lld bytes=%u bursts=%u ok=%u crc=%u noack=%u rest=%u",
               (unsigned) e.seq, (unsigned long long) e.t_us, e.epoch, (unsigned) e.bytes, (unsigned) e.bursts,
               (unsigned) e.cnt.ok, (unsigned) e.cnt.crc, (unsigned) e.cnt.noack, (unsigned) e.cnt.rest);
      return;
    }
    static const char *H = "0123456789abcdef";
    std::string hex;
    hex.reserve(e.data.size() * 2);
    for (uint8_t b : e.data) {
      hex += H[b >> 4];
      hex += H[b & 15];
    }
    ESP_LOGI("dbus_raw", "RAW1 seq=%u t_us=%llu dt_us=%llu n=%u hex=%s", (unsigned) e.seq,
             (unsigned long long) e.t_us, (unsigned long long) e.dt, (unsigned) e.data.size(), hex.c_str());
  }

  void learn_(const uint8_t *f, size_t n) {   // f = kompletter, geprüfter Frame
    if (n < 6) return;
    uint8_t dest = f[1], src = f[2], type = f[4];
    const uint8_t *data = f + 5;          // Nutzdaten ohne Typ-Byte
    size_t dlen = (size_t) f[3] - 1;
    if (src == 0x30 || dest == 0x30) inverter_seen = true;
    if (src == 0x22 && dest == 0x2A && type == 0x52 && dlen > 1) {
      state = data[1];
      if (state_first_ms == 0) state_first_ms = now_ms_ ? now_ms_ : 1;
      if (dlen > 2) phase = data[2];
      if (dlen > 6) door_raw = data[6];
      if (dlen > 8) end_type = data[8];
    }
    if (src == 0x22 && dest == 0x2A && type == 0x56 && dlen > 1) {
      if (data[1] == 0x00 && dlen > 3) {
        int r = data[2] << 8 | data[3];
        remaining = r == 0xFFFF ? -1 : r;
      }
      if (data[1] == 0x05 && dlen > 2) anti_crease = data[2];
      if (data[1] == 0x03 && dlen > 5) {
        op_hours_x10 = (long) data[2] << 8 | data[3];
        programmes = (long) data[4] << 8 | data[5];
      }
    }
    if (src == 0x30 && dest == 0x22 && type == 0x12 && dlen > 17) {
      drum_speed = (data[1] << 8 | data[2]) & 0x7FFF;
      temperature = data[7];
      moisture_a = data[14] << 8 | data[15];
      moisture_b = data[16] << 8 | data[17];
      motor_current = data[8] << 8 | data[9];
      motor_power = data[10] << 8 | data[11];
    }
    // Programmauswahl: volle Form (Layout 03) vom Bedienteil und als Echo der Steuerung, Kurzform 02 <Programm>
    if (type == 0x50 && ((src == 0x2A && dest == 0x22) || (src == 0x22 && dest == 0x2A))) {
      if (dlen > 13 && data[0] == 0x03) {
        program = data[13];
        dryness = data[1];
      } else if (dlen == 2 && data[0] == 0x02) {
        program = data[1];
      }
    }
    if (src == 0x2A && dest == 0x22 && type == 0x51 && dlen > 1) last_command = data[1];
  }

  // Zerlegt buf_. force = true: Rest nach Ruhezeit freigeben, auch wenn ein Frame unvollständig ist.
  void drain_(bool force) {
    size_t i = 0;
    while (i < buf_.size()) {
      size_t avail = buf_.size() - i;
      const uint8_t *p = &buf_[i];
      if (p[0] == MARKER) {
        if (avail < 4) {
          if (!force) break;
          c.rest += avail; emit_(p, avail); i += avail; break;
        }
        if (p[3] == 0) {                // jede Nachricht hat ein Typ-Byte: LL = 0 ist eine Störung, deren 1-Byte-XOR zufällig
          c.rest++;                     // passt (einmal gesehen: C9 20 20 00 C9 vor einem echten Frame); neu aufsetzen
          emit_(p, 1);
          i += 1;
          continue;
        }
        size_t total = (size_t) p[3] + 5;
        if (avail < total) {
          if (!force) break;
          c.rest++;                     // unvollständig trotz Ruhezeit: Störung oder abgebrochener Frame. Nur dieses Byte
          emit_(p, 1);                  // ist Rest; dahinter neu aufsetzen, denn dort können vollständige Frames stehen
          i += 1;
          continue;
        }
        if (xor_sum(p, total - 1) != p[total - 1]) {
          c.crc++;                      // Prüfsumme falsch: dieses Byte als Rest ausgeben und neu aufsetzen
          c.rest++;
          emit_(p, 1);
          i += 1;
          continue;
        }
        size_t rem = avail - total;
        size_t unit = total;
        if (rem == 0 && !force) break;  // ACK könnte noch kommen
        if (rem >= 1 && p[total] == ACK) {
          if (rem < 3 && !force) break;
          if (rem >= 3 && p[total + 1] == p[total - 1] && p[total + 2] == (uint8_t)(ACK ^ p[total - 1])) {
            unit = total + 3;
          } else {
            c.noack++;
          }
        } else {
          c.noack++;
        }
        c.ok++;
        learn_(p, total);
        emit_(p, unit);
        i += unit;
        continue;
      }
      if (p[0] == ACK && avail < 3 && !force) break;
      // alles bis zum nächsten möglichen Frame-/ACK-Anfang ist Rest (ein verwaister ACK zählt auch dazu)
      size_t n = 1;
      while (n < avail && p[n] != MARKER && p[n] != ACK) n++;
      c.rest += (uint32_t) n;
      emit_(p, n);
      i += n;
    }
    buf_.erase(buf_.begin(), buf_.begin() + (std::ptrdiff_t) i);
  }
};

// Einziges Rekorder-Objekt. Bewusst KEINE ESPHome-`globals`-Variable: ESPHome legt deren Typ vor den eigenen
// Includes in main.cpp an, der Typ wäre dort noch unbekannt ("'macs' was not declared in this scope").
inline Recorder &rec() {
  static Recorder r;
  return r;
}

}  // namespace macs
