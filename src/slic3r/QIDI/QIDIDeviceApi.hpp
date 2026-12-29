#pragma once

// BoSs Studio open-source local LAN Moonraker HTTP API implementation
// Replaces proprietary QIDIDeviceApi.hpp missing from the public upstream repository.

#include <string>
#include "slic3r/Utils/Http.hpp"

namespace QIDIDeviceApi {

inline std::string normalize_base_url(const std::string& raw_url) {
    if (raw_url.empty()) return {};
    std::string base = raw_url;
    if (base.rfind("http://", 0) != 0 && base.rfind("https://", 0) != 0)
        base = "http://" + base;
    while (!base.empty() && base.back() == '/')
        base.pop_back();
    return base;
}

inline bool http_get_json(const std::string& base_url, const std::string& endpoint, std::string& out_body) {
    const std::string base = normalize_base_url(base_url);
    if (base.empty()) return false;
    bool ok = false;
    std::string result;
    Slic3r::Http::get(base + endpoint)
        .timeout_max(5)
        .on_complete([&](std::string body, unsigned http_status) {
            if (http_status >= 200 && http_status < 300) {
                result = std::move(body);
                ok = true;
            }
        })
        .on_error([&](std::string, std::string, unsigned) {
            ok = false;
        })
        .perform_sync();
    if (ok) out_body = std::move(result);
    return ok;
}

inline bool get_file_list(const std::string& base_url, std::string& out_body) {
    return http_get_json(base_url, "/server/files/list?root=gcodes", out_body);
}

inline bool get_timelapse_directory(const std::string& base_url, std::string& out_body) {
    return http_get_json(base_url, "/server/files/directory?path=timelapse&extended=true", out_body);
}

inline bool get_system_info(const std::string& base_url, std::string& out_body) {
    return http_get_json(base_url, "/machine/system_info", out_body);
}

inline bool get_client_info(const std::string& base_url, std::string& out_body) {
    return http_get_json(base_url, "/printer/info", out_body);
}

} // namespace QIDIDeviceApi
