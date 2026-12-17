"""Web UI for the Load Forecast agent: upload a CSV / Excel file, see the 24-hour forecast.

    python -m loadforecast.web            # http://127.0.0.1:8020

The page calls the same `handle_message` the Broker agent uses, in this process
(no Broker needed). See README, section "Giao diện web".
"""
