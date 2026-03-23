import requests
from google.transit import gtfs_realtime_pb2
import pandas as pd
import zipfile
from datetime import datetime
from matplotlib.figure import Figure
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
import seaborn as sns
import tkinter as tk
from tkinter import scrolledtext, messagebox

# Nazwa pliku ZIP z rozkładem jazdy
GTFS_ZIP_FILENAME = 'ZTMPoznanGTFS.zip'
# Adresy API ZTM Poznań
URL_POSITIONS = "https://www.ztm.poznan.pl/pl/dla-deweloperow/getGtfsRtFile?file=vehicle_positions.pb"
URL_DICTIONARY = "https://www.ztm.poznan.pl/pl/dla-deweloperow/getGtfsRtFile?file=vehicle_dictionary.csv"
# Współrzędne Poznania i API pogodowe
POZNAN_LAT = 52.4069
POZNAN_LON = 16.9299
OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"

# Słownik tłumaczący kody pogodowe WMO z API Open-Meteo
WMO_CODES = {
    0: "Bezchmurnie", 1: "Przeważnie bezchmurnie", 2: "Częściowe zachmurzenie", 3: "Pochmurno",
    45: "Mgła", 48: "Mgła osadzająca szadź", 51: "Lekka mżawka", 53: "Umiarkowana mżawka",
    55: "Gęsta mżawka", 61: "Słaby deszcz", 63: "Umiarkowany deszcz", 65: "Ulewny deszcz",
    71: "Słaby śnieg", 73: "Umiarkowany śnieg", 75: "Silny śnieg", 77: "Ziarnisty śnieg",
    80: "Przelotne opady deszczu", 81: "Umiarkowane przelotne opady", 82: "Gwałtowne ulewy",
    85: "Słabe opady śniegu", 86: "Silne opady śniegu", 95: "Burza", 96: "Burza z lekkim gradem",
    99: "Burza z silnym gradem"
}

def classify_vehicle(line_str):
    """
    Funkcja pomocnicza określająca typ pojazdu (tramwaj/autobus) na podstawie numeru linii
    Logika: Linie < 100 oraz wyjątki (201, 202, T7) to tramwaje, reszta to autobusy
    """
    line_str = str(line_str).strip()
    if line_str in ['201', '202', 'T7']:
        return 'tram'

    try:
        line_num = int(line_str)
        if line_num < 100:
            return 'tram'
    except ValueError:
        pass

    return 'bus'


def load_static_gtfs_data(zip_path):
    """
    Wczytuje dane statyczne z pliku ZIP (rozkłady jazdy)
    Pobiera identyfikatory tras i czasy przyjazdów na przystanki
    """
    gtfs_data = {}
    try:
        with zipfile.ZipFile(zip_path) as z:
            # Wczytanie pliku trips.txt (mapowanie ID przejazdu na kierunek)
            with z.open('trips.txt') as f:
                trips_df = pd.read_csv(f, usecols=['trip_id', 'trip_headsign'], dtype=str)
                gtfs_data['trips'] = trips_df.set_index('trip_id')['trip_headsign'].to_dict()

            # Wczytanie pliku stop_times.txt (czasy rozkładowe)
            with z.open('stop_times.txt') as f:
                st_df = pd.read_csv(f, usecols=['trip_id', 'stop_sequence', 'arrival_time'])
                st_df.set_index(['trip_id', 'stop_sequence'], inplace=True)
                gtfs_data['stop_times'] = st_df
    except Exception as e:
        print(f"Błąd ZIP: {e}")
        return None
    return gtfs_data


def calculate_delay_data(trip_id, stop_seq, timestamp, static_data):
    """
    Oblicza opóźnienie pojazdu porównując czas z timestamp
    z czasem rozkładowym dla danego przystanku (stop_seq)
    """
    headsign = "Nieznany"
    if trip_id in static_data['trips']:
        headsign = static_data['trips'][trip_id]

    result = {"headsign": headsign, "scheduled_time": None, "delay_minutes": None, "status": "Brak danych"}

    try:
        if (trip_id, stop_seq) not in static_data['stop_times'].index:
            result["status"] = "Brak w rozkładzie"
            return result

        # Pobranie czasu planowego z rozkładu
        schedule_row = static_data['stop_times'].loc[(trip_id, stop_seq)]
        if isinstance(schedule_row, pd.DataFrame):
            schedule_time_str = schedule_row.iloc[0]['arrival_time']
        else:
            schedule_time_str = schedule_row['arrival_time']

        # Parsowanie czasu
        time_parts = schedule_time_str.split(':')
        h, m, s = int(time_parts[0]), int(time_parts[1]), int(time_parts[2])
        if h >= 24: h -= 24

        # Obliczenie różnicy czasu
        now = datetime.now()
        sched_dt = now.replace(hour=h, minute=m, second=s, microsecond=0)
        gps_dt = datetime.fromtimestamp(timestamp)
        delta = gps_dt - sched_dt
        delay_min = delta.total_seconds() / 60.0

        result["scheduled_time"] = f"{h:02d}:{m:02d}"
        result["delay_minutes"] = round(delay_min, 1)

        # Ustalenie statusu
        if delay_min > 2:
            result["status"] = "Spóźniony"
        elif delay_min < -1:
            result["status"] = "Przed czasem"
        else:
            result["status"] = "O czasie"

        return result
    except Exception:
        result["status"] = "Błąd obliczeń"
        return result

def get_weather_open_meteo():
    """
    Pobiera aktualną pogodę dla Poznania z API Open-Meteo
    Zwraca temperaturę i opis pogody
    """
    try:
        params = {"latitude": POZNAN_LAT, "longitude": POZNAN_LON, "current_weather": "true"}
        response = requests.get(OPEN_METEO_URL, params=params)
        response.raise_for_status()
        data = response.json()
        current = data.get("current_weather", {})
        w_code = current.get("weathercode")
        desc = WMO_CODES.get(w_code, "Nieznany")
        return {'weather_temp': current.get("temperature"), 'weather_desc': desc}
    except Exception:
        return {'weather_temp': None, 'weather_desc': "Błąd"}


def get_live_dataframe(static_data):
    """
    Główna funkcja laczaca dane.
    1. Pobiera pozycje GPS (GTFS-RT).
    2. Pobiera pogodę.
    3. Dla każdego pojazdu oblicza opóźnienie i klasyfikuje typ (bus/tram).
    Zwraca gotowy df.
    """
    if not static_data: return pd.DataFrame()

    feed = gtfs_realtime_pb2.FeedMessage()
    try:
        response = requests.get(URL_POSITIONS)
        feed.ParseFromString(response.content)
    except Exception:
        return pd.DataFrame()

    weather_data = get_weather_open_meteo()
    data_rows = []

    for entity in feed.entity:
        if entity.HasField('vehicle'):
            v = entity.vehicle
            if v.position.latitude == 0: continue

            line = v.trip.route_id if v.trip.route_id else "?"
            v_type = classify_vehicle(line)

            delay_details = calculate_delay_data(v.trip.trip_id, v.current_stop_sequence, v.timestamp, static_data)

            row = {
                "line": line,
                "type": v_type,
                "vehicle_id": v.vehicle.id,
                "status": delay_details["status"],
                "delay_minutes": delay_details["delay_minutes"],
                "weather_temp_c": weather_data['weather_temp'],
                "weather_desc": weather_data['weather_desc']
            }
            data_rows.append(row)

    df = pd.DataFrame(data_rows)
    if df.empty: return df
    return df

# GUI

class ZtmApp:
    def __init__(self, root):
        self.root = root
        self.root.title("ZTM Poznań Monitoring")
        self.root.geometry("1300x750")

        # Inicjalizacja danych
        self.static_data = load_static_gtfs_data(GTFS_ZIP_FILENAME)
        self.current_df = pd.DataFrame()
        self.canvas_widget = None

        # Lewy panel: Kontrolki
        self.left_frame = tk.Frame(root, width=400, padx=10, pady=10)
        self.left_frame.pack(side=tk.LEFT, fill=tk.Y)

        # Prawy panel: Wykresy
        self.right_frame = tk.Frame(root, bg="white", padx=10, pady=10)
        self.right_frame.pack(side=tk.RIGHT, expand=True, fill=tk.BOTH)

        # Etykieta statusu
        self.status_label = tk.Label(self.left_frame, text="Pobierz dane.", fg="blue", wraplength=380)
        self.status_label.pack(pady=(0, 10))

        # Sekcja filtrów
        filter_frame = tk.LabelFrame(self.left_frame, text="Filtruj wg typu pojazdu", padx=5, pady=5)
        filter_frame.pack(pady=5, fill=tk.X)

        self.filter_var = tk.StringVar(value="all")

        tk.Radiobutton(filter_frame, text="Wszystkie pojazdy", variable=self.filter_var, value="all").pack(anchor=tk.W)
        tk.Radiobutton(filter_frame, text="Tylko Autobusy", variable=self.filter_var, value="bus").pack(anchor=tk.W)
        tk.Radiobutton(filter_frame, text="Tylko Tramwaje", variable=self.filter_var, value="tram").pack(anchor=tk.W)

        # Przyciski akcji
        btn_frame = tk.Frame(self.left_frame)
        btn_frame.pack(pady=10, fill=tk.X)

        self.btn_update = tk.Button(btn_frame, text="1. Pobierz Dane", command=self.update_data, height=2, bg="#dddddd")
        self.btn_update.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=2)

        self.btn_charts = tk.Button(btn_frame, text="2. Pokaż Raport", command=self.show_analysis, height=2,
                                    bg="#dddddd", state=tk.DISABLED)
        self.btn_charts.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=2)

        # Pole tekstowe na raport
        self.text_area = scrolledtext.ScrolledText(self.left_frame, width=50, height=35, font=("Consolas", 9))
        self.text_area.pack(pady=10, fill=tk.BOTH, expand=True)

        # Placeholder na wykresy (tekst początkowy)
        self.placeholder_label = tk.Label(self.right_frame, text="Tu pojawią się wykresy", bg="white", fg="gray")
        self.placeholder_label.place(relx=0.5, rely=0.5, anchor="center")

    def update_data(self):
        # Obsługa przycisku 'Pobierz Dane'
        if not self.static_data:
            messagebox.showerror("Błąd", "Nie wczytano danych statycznych (ZIP).")
            return

        self.status_label.config(text="Pobieranie danych...", fg="orange")
        self.root.update()

        # Pobranie nowych danych do DataFrame
        self.current_df = get_live_dataframe(self.static_data)

        if not self.current_df.empty:
            count = len(self.current_df)
            trams = len(self.current_df[self.current_df['type'] == 'tram'])
            buses = len(self.current_df[self.current_df['type'] == 'bus'])

            time_now = datetime.now().strftime('%H:%M:%S')
            status_txt = f"Dane z {time_now}.\nŁącznie: {count} (Tram: {trams}, Bus: {buses})"

            self.status_label.config(text=status_txt, fg="green")
            self.btn_charts.config(state=tk.NORMAL)
            messagebox.showinfo("Sukces", f"Pobrano dane.\nAutobusy: {buses}\nTramwaje: {trams}")
        else:
            self.status_label.config(text="Błąd pobierania lub brak pojazdów", fg="red")

    def show_analysis(self):
        # Obsługa przycisku 'Pokaż Raport' - generuje tekst i wykresy
        df_raw = self.current_df
        if df_raw.empty: return

        # 1. Filtrowanie danych wg wyboru użytkownika
        selected_filter = self.filter_var.get()
        filter_name = "Wszystkie"

        if selected_filter == 'tram':
            df_filtered = df_raw[df_raw['type'] == 'tram'].copy()
            filter_name = "Tramwaje"
        elif selected_filter == 'bus':
            df_filtered = df_raw[df_raw['type'] == 'bus'].copy()
            filter_name = "Autobusy"
        else:
            df_filtered = df_raw.copy()

        # Uwzględnia tylko opóźnienia >= 0 (ignoruje pojazdy przed czasem)
        df_analysis = df_filtered[df_filtered['delay_minutes'] >= 0].copy()

        # 2. Generowanie raportu tekstowego
        self.text_area.delete(1.0, tk.END)
        current_temp = df_raw['weather_temp_c'].iloc[0]
        current_desc = df_raw['weather_desc'].iloc[0]
        weather_info = f"Pogoda: {current_desc}, {current_temp}°C"

        if not df_analysis.empty:
            avg_delay = df_analysis['delay_minutes'].mean()
            max_delay = df_analysis['delay_minutes'].max()
            severe_delay = len(df_analysis[df_analysis['delay_minutes'] > 5])

            line_stats = df_analysis.groupby('line')['delay_minutes'].mean().reset_index()
            line_stats = line_stats.sort_values(by='delay_minutes', ascending=False)
        else:
            avg_delay = 0
            max_delay = 0
            severe_delay = 0
            line_stats = pd.DataFrame(columns=['line', 'delay_minutes'])

        report = f"""RAPORT: {filter_name.upper()}
WARUNKI: {weather_info}
----------------------------------------

Liczba pojazdów (w ruchu): {len(df_analysis)}
Średnie opóźnienie:          {avg_delay:.2f} min
Maksymalne opóźnienie:       {max_delay:.2f} min
Opóźnienia > 5 min:          {severe_delay}

[TOP 10 OPÓŹNIEŃ - {filter_name}]
"""
        if not line_stats.empty:
            report += line_stats.head(10).to_string(index=False)
        else:
            report += "Brak danych spełniających kryteria."

        self.text_area.insert(tk.END, report)

        # 3. Generowanie wykresów
        if self.canvas_widget:
            self.canvas_widget.get_tk_widget().destroy()
        self.placeholder_label.destroy()

        sns.set_theme(style="whitegrid")
        fig = Figure(figsize=(8, 6), dpi=100)
        fig.suptitle(f'Analiza: {filter_name} | {weather_info}', fontsize=12)

        ax1 = fig.add_subplot(211) # Wykres górny
        ax2 = fig.add_subplot(212) # Wykres dolny

        if not df_analysis.empty:
            # Ustawienie kolorów zależnie od typu
            plot_color = 'skyblue'
            if selected_filter == 'tram': plot_color = 'lightgreen'
            if selected_filter == 'bus': plot_color = 'salmon'

            # Histogram opóźnień
            sns.histplot(data=df_analysis, x='delay_minutes', bins=30, kde=True, ax=ax1, color=plot_color)
            ax1.set_title(f'Rozkład opóźnień ({filter_name})')
            ax1.set_xlim(left=0)

            # Wykres słupkowy TOP 10
            top_10 = line_stats.head(10)
            palette = 'Greens_r' if selected_filter == 'tram' else ('Reds_r' if selected_filter == 'bus' else 'Blues_r')

            sns.barplot(data=top_10, x='line', y='delay_minutes', ax=ax2, palette=palette)
            ax2.set_title('Top 10 linii z największym opóźnieniem')
            ax2.set_xlabel('Linia')
            ax2.set_ylabel('Średnie (min)')
        else:
            ax1.text(0.5, 0.5, "Brak danych", ha='center')

        fig.tight_layout()

        # Osadzenie wykresu w oknie Tkinter
        canvas = FigureCanvasTkAgg(fig, master=self.right_frame)
        canvas.draw()

        self.canvas_widget = canvas
        self.canvas_widget.get_tk_widget().pack(side=tk.TOP, fill=tk.BOTH, expand=True)


if __name__ == "__main__":
    root = tk.Tk()
    app = ZtmApp(root)
    root.mainloop()