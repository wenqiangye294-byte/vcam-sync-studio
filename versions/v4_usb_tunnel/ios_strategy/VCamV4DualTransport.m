#import "VCamV4DualTransport.h"
#import <arpa/inet.h>
#import <netinet/in.h>
#import <sys/socket.h>
#import <unistd.h>

@implementation VCamV4DualTransport

+ (BOOL)isLocalPortReachable:(uint16_t)port {
    int fd = socket(AF_INET, SOCK_STREAM, 0);
    if (fd < 0) return NO;
    struct timeval tv;
    tv.tv_sec = 0;
    tv.tv_usec = 120000;
    setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof(tv));

    struct sockaddr_in addr;
    memset(&addr, 0, sizeof(addr));
    addr.sin_family = AF_INET;
    addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    addr.sin_port = htons(port);

    BOOL ok = (connect(fd, (struct sockaddr *)&addr, sizeof(addr)) == 0);
    close(fd);
    return ok;
}

+ (NSURL *)preferredSyncURLWithUSBPort:(uint16_t)usbPort
                              wifiHost:(NSString *)wifiHost
                              wifiPort:(uint16_t)wifiPort
                                  path:(NSString *)path {
    NSString *cleanPath = [path hasPrefix:@"/"] ? path : [@"/" stringByAppendingString:path ?: @""];
    if (usbPort > 0 && [self isLocalPortReachable:usbPort]) {
        return [NSURL URLWithString:[NSString stringWithFormat:@"http://127.0.0.1:%u%@", usbPort, cleanPath]];
    }
    return [NSURL URLWithString:[NSString stringWithFormat:@"http://%@:%u%@", wifiHost ?: @"127.0.0.1", wifiPort, cleanPath]];
}

@end
