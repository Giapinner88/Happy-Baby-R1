// The START teleop flag reaches hb_integration only on full status heartbeats;
// audio-only messages must not carry it (integration keeps the last value).
#include <cassert>
#include <cstdlib>
#include <iostream>
#include <string>

#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>

#include "audio/IntegrationNotifier.hpp"

namespace {

std::string Receive(int fd) {
    char buffer[256];
    const ssize_t count = recv(fd, buffer, sizeof(buffer) - 1, 0);
    assert(count > 0);
    return std::string(buffer, static_cast<size_t>(count));
}

}  // namespace

int main() {
    char dir_template[] = "/tmp/hb_notifier_testXXXXXX";
    const char* dir = mkdtemp(dir_template);
    assert(dir != nullptr);
    const std::string path = std::string(dir) + "/integration.sock";
    setenv("HB_INTEGRATION_SOCKET", path.c_str(), 1);

    const int fd = socket(AF_UNIX, SOCK_DGRAM, 0);
    assert(fd >= 0);
    sockaddr_un addr{};
    addr.sun_family = AF_UNIX;
    std::strncpy(addr.sun_path, path.c_str(), sizeof(addr.sun_path) - 1);
    assert(bind(fd, reinterpret_cast<sockaddr*>(&addr), sizeof(addr)) == 0);

    IntegrationNotifier notifier;
    notifier.Send(false, true, "LOCOMOTION", "walk", 1);
    assert(Receive(fd) == "v=1 busy=0 armed=1 state=LOCOMOTION mode=walk teleop=1");
    notifier.Send(false, true, "LOCOMOTION", "teleop", 0);
    assert(Receive(fd) == "v=1 busy=0 armed=1 state=LOCOMOTION mode=teleop teleop=0");
    notifier.Send(true, false);
    assert(Receive(fd) == "v=1 busy=1 armed=0");

    close(fd);
    unlink(path.c_str());
    rmdir(dir);
    std::cout << "integration_notifier_test OK\n";
    return 0;
}
