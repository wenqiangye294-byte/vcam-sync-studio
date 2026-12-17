#import "LocalBridgeServer.h"
#import "../shared/VCamProtocol.h"
#import <arpa/inet.h>
#import <netinet/in.h>
#import <string.h>
#import <sys/socket.h>
#import <unistd.h>

@interface LocalBridgeServer ()
@property (nonatomic, assign) int listenFD;
@property (nonatomic, assign) BOOL running;
@property (nonatomic, strong) dispatch_queue_t serverQueue;
@end

@implementation LocalBridgeServer

+ (instancetype)sharedServer {
    static LocalBridgeServer *instance = nil;
    static dispatch_once_t onceToken;
    dispatch_once(&onceToken, ^{
        instance = [[LocalBridgeServer alloc] init];
    });
    return instance;
}

- (instancetype)init {
    self = [super init];
    if (self) {
        _listenFD = -1;
        _serverQueue = dispatch_queue_create("com.vcamsync.localbridge", DISPATCH_QUEUE_SERIAL);
    }
    return self;
}

- (void)start {
    dispatch_async(self.serverQueue, ^{
        if (self.running) return;
        int fd = socket(AF_INET, SOCK_STREAM, 0);
        if (fd < 0) return;

        int yes = 1;
        setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &yes, sizeof(yes));

        struct sockaddr_in addr;
        memset(&addr, 0, sizeof(addr));
        addr.sin_family = AF_INET;
        addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
        addr.sin_port = htons(VCamLocalBridgePort);

        if (bind(fd, (struct sockaddr *)&addr, sizeof(addr)) != 0 || listen(fd, 16) != 0) {
            close(fd);
            return;
        }

        self.listenFD = fd;
        self.running = YES;
        [self acceptLoop];
    });
}

- (void)stop {
    self.running = NO;
    if (self.listenFD >= 0) {
        close(self.listenFD);
        self.listenFD = -1;
    }
}

- (void)acceptLoop {
    while (self.running && self.listenFD >= 0) {
        struct sockaddr_in cli;
        socklen_t len = sizeof(cli);
        int clientFD = accept(self.listenFD, (struct sockaddr *)&cli, &len);
        if (clientFD < 0) {
            if (!self.running) break;
            continue;
        }
        int noSigPipe = 1;
        setsockopt(clientFD, SOL_SOCKET, SO_NOSIGPIPE, &noSigPipe, sizeof(noSigPipe));
        dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
            [self handleClientFD:clientFD];
        });
    }
}

- (void)handleClientFD:(int)clientFD {
    NSMutableData *buf = [NSMutableData data];
    uint8_t tmp[4096];
    NSRange headerEnd = NSMakeRange(NSNotFound, 0);
    NSData *sep = [@"\r\n\r\n" dataUsingEncoding:NSUTF8StringEncoding];

    while (buf.length < 262144) {
        ssize_t n = recv(clientFD, tmp, sizeof(tmp), 0);
        if (n <= 0) break;
        [buf appendBytes:tmp length:(NSUInteger)n];
        headerEnd = [buf rangeOfData:sep options:0 range:NSMakeRange(0, buf.length)];
        if (headerEnd.location != NSNotFound) break;
    }

    if (headerEnd.location == NSNotFound) {
        close(clientFD);
        return;
    }

    NSData *headerData = [buf subdataWithRange:NSMakeRange(0, headerEnd.location)];
    NSString *headerStr = [[NSString alloc] initWithData:headerData encoding:NSUTF8StringEncoding] ?: @"";
    NSArray<NSString *> *lines = [headerStr componentsSeparatedByString:@"\r\n"];
    NSString *requestLine = lines.firstObject ?: @"";
    NSInteger contentLength = 0;
    for (NSString *line in lines) {
        NSRange colon = [line rangeOfString:@":"];
        if (colon.location != NSNotFound) {
            NSString *k = [[line substringToIndex:colon.location] stringByTrimmingCharactersInSet:[NSCharacterSet whitespaceCharacterSet]].lowercaseString;
            if ([k isEqualToString:@"content-length"]) {
                contentLength = [[line substringFromIndex:colon.location + 1] integerValue];
            }
        }
    }

    NSUInteger bodyStart = headerEnd.location + sep.length;
    while ((NSInteger)(buf.length - bodyStart) < contentLength && buf.length < 524288) {
        ssize_t n = recv(clientFD, tmp, sizeof(tmp), 0);
        if (n <= 0) break;
        [buf appendBytes:tmp length:(NSUInteger)n];
    }

    if ([requestLine containsString:@"GET /api/hook/manifest"]) {
        NSString *qPath = [VCamMasterDirectory stringByAppendingPathComponent:VCamQueueFilename];
        NSData *qData = [NSData dataWithContentsOfFile:qPath] ?: [@"{}" dataUsingEncoding:NSUTF8StringEncoding];
        NSString *hdr = [NSString stringWithFormat:@"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: %lu\r\nConnection: close\r\n\r\n", (unsigned long)qData.length];
        NSMutableData *outData = [[hdr dataUsingEncoding:NSUTF8StringEncoding] mutableCopy];
        [outData appendData:qData];
        send(clientFD, outData.bytes, outData.length, 0);
        close(clientFD);
        return;
    }

    if ([requestLine containsString:@"GET /api/hook/current.jpg"]) {
        NSString *qPath = [VCamMasterDirectory stringByAppendingPathComponent:VCamQueueFilename];
        NSString *sPath = [VCamMasterDirectory stringByAppendingPathComponent:VCamStateFilename];
        NSData *qData = [NSData dataWithContentsOfFile:qPath];
        NSData *sData = [NSData dataWithContentsOfFile:sPath];
        NSData *imgData = nil;
        if (qData) {
            id qParsed = [NSJSONSerialization JSONObjectWithData:qData options:0 error:nil];
            if ([qParsed isKindOfClass:[NSDictionary class]]) {
                NSDictionary *prod = [qParsed[@"product"] isKindOfClass:[NSDictionary class]] ? qParsed[@"product"] : nil;
                NSArray *photos = [prod[@"photos"] isKindOfClass:[NSArray class]] ? prod[@"photos"] : @[];
                NSInteger cursor = [prod[@"photo_cursor"] integerValue];
                if (sData) {
                    id sParsed = [NSJSONSerialization JSONObjectWithData:sData options:0 error:nil];
                    if ([sParsed isKindOfClass:[NSDictionary class]] && [sParsed[@"revision"] integerValue] == [qParsed[@"revision"] integerValue]) {
                        cursor = [sParsed[@"photo_cursor"] integerValue];
                    }
                }
                if (photos.count > 0) {
                    NSInteger idx = MAX(0, MIN(cursor, (NSInteger)photos.count - 1));
                    NSString *fn = photos[(NSUInteger)idx][@"filename"];
                    if ([fn isKindOfClass:[NSString class]] && fn.length > 0) {
                        NSString *mediaPath = [[VCamMasterDirectory stringByAppendingPathComponent:VCamMediaSubdir] stringByAppendingPathComponent:fn];
                        imgData = [NSData dataWithContentsOfFile:mediaPath];
                    }
                }
            }
        }
        if (imgData.length > 0) {
            NSString *hdr = [NSString stringWithFormat:@"HTTP/1.1 200 OK\r\nContent-Type: image/jpeg\r\nContent-Length: %lu\r\nConnection: close\r\n\r\n", (unsigned long)imgData.length];
            NSMutableData *outData = [[hdr dataUsingEncoding:NSUTF8StringEncoding] mutableCopy];
            [outData appendData:imgData];
            send(clientFD, outData.bytes, outData.length, 0);
        } else {
            const char *notFound = "HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n";
            send(clientFD, notFound, strlen(notFound), 0);
        }
        close(clientFD);
        return;
    }

    if ([requestLine containsString:@"POST /api/hook/event"] && contentLength > 0 && buf.length >= bodyStart + (NSUInteger)contentLength) {
        NSData *bodyData = [buf subdataWithRange:NSMakeRange(bodyStart, (NSUInteger)contentLength)];
        id parsed = [NSJSONSerialization JSONObjectWithData:bodyData options:0 error:nil];
        if ([parsed isKindOfClass:[NSDictionary class]] && self.onHookEvent) {
            self.onHookEvent(parsed);
        }
    }

    const char *resp = "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 11\r\nConnection: close\r\n\r\n{\"ok\":true}";
    send(clientFD, resp, strlen(resp), 0);
    close(clientFD);
}

@end
