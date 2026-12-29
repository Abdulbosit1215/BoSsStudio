#pragma once

// BoSs Studio open-source stub for proprietary QIDI cloud P2PManager
// (BoSs Studio uses direct local LAN Moonraker without cloud P2P relay).

#include <atomic>
#include <cstdint>
#include <functional>
#include <string>
#include <vector>

class P2PManager {
public:
    struct ConnectParams {
        std::string device_id;
        std::string user_token;
        std::string server;
        std::string relay_list;
    };

    struct FileTransferOptions {
        std::atomic<bool>* cancel = nullptr;
        std::function<void(int64_t, int64_t)> progress;
    };

    struct FileTransferResult {
        bool ok = false;
        bool cancelled = false;
        int64_t bytes = 0;
        int64_t total = 0;
        std::string cancelReason;
    };

    static P2PManager& instance() {
        static P2PManager inst;
        return inst;
    }

    static ConnectParams makeConnectParams(
        const std::string& license,
        const std::string& server,
        const std::string& relay_list)
    {
        ConnectParams p;
        p.device_id = license;
        p.server = server;
        p.relay_list = relay_list;
        return p;
    }

    bool isConnected() const { return false; }

    bool ensureConnection(const ConnectParams&, std::function<void(bool)> cb = nullptr) {
        if (cb) cb(false);
        return false;
    }

    void disconnect() {}

    FileTransferResult uploadFile(const std::string&, const std::string&, const FileTransferOptions& = {}) {
        FileTransferResult r;
        r.ok = false;
        r.cancelReason = "Cloud P2P disabled in open-source build (use direct LAN mode)";
        return r;
    }

    FileTransferResult downloadFile(const std::string&, const std::string&, const FileTransferOptions& = {}) {
        FileTransferResult r;
        r.ok = false;
        r.cancelReason = "Cloud P2P disabled in open-source build (use direct LAN mode)";
        return r;
    }
};
