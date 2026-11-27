# ColdTrace user guide

ColdTrace shows the temperature of a simulated refrigerator and records one alarm each time the temperature crosses from 8 °C or below to above 8 °C.

## Open the dashboard

Extract the ZIP and open the `ColdTrace` folder. You need Python 3.10 or later and a web browser. No extra Python packages are required.

- **Windows** — Double-click `run.cmd`. You can also open a terminal in this folder and run `py -3 app.py --open`.
- **macOS or Linux** — Open a terminal in this folder and run `python3 app.py --open`.

The sensor starts taking one reading per second. If the browser does not open, visit `http://127.0.0.1:8080`. If a port is already in use, add `--http-port 0 --udp-port 0 --tcp-port 0` to the terminal command and open the address it prints.

## Use the monitor

| Under **Sensor simulator**, select | What to expect |
| --- | --- |
| **Normal cooling** | The temperature stays below the alarm threshold. |
| **Temperature excursion** | The temperature rises above 8 °C and cools again. Check **High-temperature alarms** for the first reading of each warm episode. |
| **UDP loss experiment** | The receiver deliberately discards automatic UDP readings whose sequence number is a multiple of three. The chart leaves gaps. A TCP alarm can still appear for a discarded reading. |

Select **Pause sampling** to stop automatic readings. Under **Manual reading**, enter a temperature from −30 to 50 °C and select **Send reading**. Select **Start sampling** to resume automatic readings.

![ColdTrace dashboard with a temperature chart, sampling controls and stored alarms](docs/dashboard.png)

## Check a threshold crossing

With sampling paused, note the number of stored alarms. Send `4.0`, then `9.5`, then `9.5` °C. The alarm total increases by one. The first 9.5 °C reading starts the warm episode, and the second reading continues it.

In the alarm table, **UDP sample** shows what happened to the reading with the same sequence number. **Received** means it reached the chart. **Discarded by experiment** means the receiver deliberately dropped it. **Latest storage ACK** gives the last time the sensor received confirmation that an alarm was saved.

## Export and close

Select **Download CSV** to save the full alarm history. The table shows up to ten recent alarms. Press **Ctrl+C** in the server terminal to quit. When you start ColdTrace again from the same folder, saved alarms remain available and the live chart and UDP sample counts start fresh.
