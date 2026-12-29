#pragma once

// BoSs Studio open-source local LAN Moonraker bridge for QIDIDeviceWebSocket.
// Replaces proprietary QIDIDeviceWebSocket.hpp missing from the public upstream repository.

#include <atomic>
#include <functional>
#include <map>
#include <memory>
#include <mutex>
#include <string>
#include <vector>

#include "nlohmann/json.hpp"
#include "slic3r/Utils/Http.hpp"

class QIDIDeviceWebSocket {
public:
    std::function<void(const std::string&, const std::string&)> on_status_changed;
    std::function<void(const std::string&, const nlohmann::json&)> on_message_received;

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
        {
            std::lock_guard<std::mutex> lk(m_mtx);
            m_endpoints[device_id] = url;
        }
        if (on_status_changed)
            on_status_changed(device_id, "ready");
        return true;
    }

    void stopConnection(const std::string& device_id) {
        std::lock_guard<std::mutex> lk(m_mtx);
        m_endpoints.erase(device_id);
    }

    void sendSubscribeMessage(const std::string&) {}
    void getAllErrorList(const std::string&) {}

    bool sendCommand(const std::string& device_id, const nlohmann::json& params, const std::string& method, std::string& command_id) {
        std::string base;
        {
            std::lock_guard<std::mutex> lk(m_mtx);
            auto it = m_endpoints.find(device_id);
            if (it == m_endpoints.end()) return false;
            base = it->second;
        }
        command_id = std::to_string(++m_seq);
        std::string endpoint = "/printer/gcode/script";
        if (method == "printer.print.pause") endpoint = "/printer/print/pause";
        else if (method == "printer.print.resume") endpoint = "/printer/print/resume";
        else if (method == "printer.print.cancel") endpoint = "/printer/print/cancel";
        else if (method == "server.files.delete_file") endpoint = "/server/files/gcodes";

        bool ok = false;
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
        ids.reserve(m_endpoints.size());
        for (const auto& kv : m_endpoints)
            ids.push_back(kv.first);
        return ids;
    }

private:
    mutable std::mutex m_mtx;
    std::map<std::string, std::string> m_endpoints;
    std::atomic<uint64_t> m_seq{0};
};
