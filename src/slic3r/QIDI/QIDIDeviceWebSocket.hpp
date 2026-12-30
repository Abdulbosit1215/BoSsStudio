#pragma once

// BoSs Studio open-source LAN + Tailscale Moonraker live-polling & command bridge
// Replaces proprietary QIDIDeviceWebSocket.hpp missing from the public upstream repository.

#include <atomic>
#include <chrono>
#include <functional>
#include <map>
#include <memory>
#include <mutex>
#include <string>
#include <thread>
#include <vector>

#include "nlohmann/json.hpp"
#include "slic3r/Utils/Http.hpp"

class QIDIDeviceWebSocket {
public:
    std::function<void(const std::string&, const std::string&)> on_status_changed;
    std::function<void(const std::string&, const nlohmann::json&)> on_message_received;

    ~QIDIDeviceWebSocket() {
        std::vector<std::string> ids = getConnectionIds();
        for (const auto& id : ids)
            stopConnection(id);
    }

    template <typename DevicePtr>
    bool connect(const std::string& device_id, const DevicePtr& device) {
        if (!device) return false;
        std::string url = device->m_ip;
        if (url.empty()) url = device->m_frp_url;
        if (url.empty()) return false;
        if (url.rfind("http://", 0) != 0 && url.rfind("https://", 0) != 0)
            url = "http://" + url;
        if (url.find(':', 7) == std::string::npos)
            url += ":7125";

        stopConnection(device_id);

        auto conn = std::make_shared<ConnState>();
        conn->base_url = url;
        conn->running.store(true);

        {
            std::lock_guard<std::mutex> lk(m_mtx);
            m_connections[device_id] = conn;
        }

        if (on_status_changed)
            on_status_changed(device_id, "ready");

        // Start lightweight background Moonraker poller (works identically over LAN & Tailscale)
        conn->poller = std::thread([this, device_id, conn]() {
            const std::string query =
                "/printer/objects/query?"
                "extruder&heater_bed&heater_generic%20chamber&print_stats&virtual_sdcard&save_variables";
            int consecutive_fail = 0;
            while (conn->running.load()) {
                bool ok = false;
                std::string body;
                Slic3r::Http::get(conn->base_url + query)
                    .timeout_max(4)
                    .on_complete([&](std::string resp, unsigned status) {
                        if (status >= 200 && status < 300) {
                            body = std::move(resp);
                            ok = true;
                        }
                    })
                    .on_error([&](std::string, std::string, unsigned) {
                        ok = false;
                    })
                    .perform_sync();

                if (!conn->running.load()) break;

                if (ok) {
                    consecutive_fail = 0;
                    try {
                        nlohmann::json parsed = nlohmann::json::parse(body);
                        if (parsed.contains("result") && parsed["result"].contains("status")) {
                            const auto& st = parsed["result"]["status"];
                            if (on_message_received) {
                                nlohmann::json ws_msg;
                                ws_msg["method"] = "notify_status_update";
                                ws_msg["params"] = nlohmann::json::array({ st });
                                on_message_received(device_id, ws_msg);
                            }
                            if (on_status_changed && st.contains("print_stats") && st["print_stats"].contains("state")) {
                                std::string pstate = st["print_stats"]["state"].get<std::string>();
                                on_status_changed(device_id, pstate.empty() ? "ready" : pstate);
                            }
                        }
                    } catch (...) {}
                } else if (++consecutive_fail >= 4) {
                    // Only report offline after 4 consecutive missed polls (~10s), avoiding false flips
                    if (on_status_changed)
                        on_status_changed(device_id, "offline");
                }

                for (int i = 0; i < 25 && conn->running.load(); ++i)
                    std::this_thread::sleep_for(std::chrono::milliseconds(100));
            }
        });
        return true;
    }

    void stopConnection(const std::string& device_id) {
        std::shared_ptr<ConnState> conn;
        {
            std::lock_guard<std::mutex> lk(m_mtx);
            auto it = m_connections.find(device_id);
            if (it != m_connections.end()) {
                conn = it->second;
                m_connections.erase(it);
            }
        }
        if (conn) {
            conn->running.store(false);
            if (conn->poller.joinable()) {
                if (conn->poller.get_id() == std::this_thread::get_id())
                    conn->poller.detach();
                else
                    conn->poller.join();
            }
        }
    }

    void sendSubscribeMessage(const std::string&) {}
    void getAllErrorList(const std::string&) {}

    bool sendCommand(const std::string& device_id, const nlohmann::json& params, const std::string& method, std::string& command_id) {
        std::string base;
        {
            std::lock_guard<std::mutex> lk(m_mtx);
            auto it = m_connections.find(device_id);
            if (it == m_connections.end()) return false;
            base = it->second->base_url;
        }
        command_id = std::to_string(++m_seq);
        bool ok = false;
        if (method == "server.files.delete_file") {
            std::string path_arg;
            if (params.is_object() && params.contains("path") && params["path"].is_string())
                path_arg = params["path"].get<std::string>();
            else if (params.is_object() && params.contains("filename") && params["filename"].is_string())
                path_arg = params["filename"].get<std::string>();
            if (path_arg.empty()) return false;
            std::string del_url = base + "/server/files/" + path_arg;
            Slic3r::Http::del(del_url)
                .timeout_max(8)
                .on_complete([&](std::string, unsigned status) {
                    ok = (status >= 200 && status < 300);
                })
                .on_error([&](std::string, std::string, unsigned) {
                    ok = false;
                })
                .perform_sync();
            return ok;
        }

        std::string endpoint = "/printer/gcode/script";
        if (method == "printer.print.pause") endpoint = "/printer/print/pause";
        else if (method == "printer.print.resume") endpoint = "/printer/print/resume";
        else if (method == "printer.print.cancel") endpoint = "/printer/print/cancel";

        Slic3r::Http::post(base + endpoint)
            .header("Content-Type", "application/json")
            .set_post_body(params.dump())
            .timeout_max(8)
            .on_complete([&](std::string, unsigned status) {
                ok = (status >= 200 && status < 300);
            })
            .on_error([&](std::string, std::string, unsigned) {
                ok = false;
            })
            .perform_sync();
        return ok;
    }

    std::vector<std::string> getConnectionIds() const {
        std::lock_guard<std::mutex> lk(m_mtx);
        std::vector<std::string> ids;
        ids.reserve(m_connections.size());
        for (const auto& kv : m_connections)
            ids.push_back(kv.first);
        return ids;
    }

private:
    struct ConnState {
        std::string base_url;
        std::atomic<bool> running{false};
        std::thread poller;
    };

    mutable std::mutex m_mtx;
    std::map<std::string, std::shared_ptr<ConnState>> m_connections;
    std::atomic<uint64_t> m_seq{0};
};
