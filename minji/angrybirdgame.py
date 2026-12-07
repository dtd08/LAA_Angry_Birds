import math
import socket

import pygame
import pymunk

# Wi-Fi 모드에서는 Windows에서 먼저 ESP8266-Slingshot 네트워크에 연결한다.
# USB는 serial, 방향키 테스트는 keyboard를 사용한다.
INPUT_MODE = "serial" 
ESP8266_ENDPOINT = ("192.168.4.1", 4210)
WIFI_POLL_MS = 33
RESTART_DOUBLE_CLICK_MS = 500
# The neutral posture measured about 95.3 degrees before calibration.
SENSOR_NEUTRAL_DEG = 95.3
SENSOR_TILT_RANGE_DEG = 22.5  # Tilt from neutral to reach either aim limit.
PORT = "COM4"
BAUD_RATE = 115200

WIDTH, HEIGHT = 900, 480
GROUND_Y = 430
START_X, START_Y = 100, 360
BALL_RADIUS = 10
GRAVITY = 480       # 픽셀/s²
DEFAULT_PULL = 65.0
MIN_PULL = 5       # 이 값 미만이면 발사하지 않음
MAX_SPEED = 740    # 픽셀/s

# 물리 설정
PHYSICS_STEP = 1 / 240      # 고정 시간 간격으로 시뮬레이션해야 쌓인 블록이 안정적이다
BALL_MASS = 6.0
WOOD_DENSITY = 0.004       # 픽셀 면적당 질량 (클수록 무거워서 잘 안 넘어진다)
WOOD_FRICTION = 0.9
WOOD_ELASTICITY = 0.05
KNOCK_ANGLE = math.radians(35)  # 이 각도 이상 기울면 쓰러진 것으로 본다
KNOCK_DROP = 18                 # 이만큼 아래로 떨어져도 쓰러진 것으로 본다
SETTLE_TIME = 0.3               # 바닥에 닿은 쓰러진 블록이 멈춰 있어야 하는 시간
BALL_RETURN_MS = 3000
BALL_MAX_TIME = 7.0


def launch_velocity(pull, angle):
    speed = MAX_SPEED * pull / 100
    radians = math.radians(angle)

    # Pygame은 화면 아래쪽으로 갈수록 y 좌표가 커짐
    return speed * math.cos(radians), -speed * math.sin(radians)


# 각 스테이지는 아래층부터 기둥 높이, 가로판 위치와 폭, 기둥 위치와 폭을 지정한다.
STAGES = (
    (
        (102, 520, 287, ((535, 18), (644, 20), (766, 20))),
        (68, 566, 225, ((584, 18), (674, 16), (750, 20))),
        (53, 602, 134, ((613, 17), (700, 17))),
    ),
    (
        (76, 583, 238, ((596, 18), (690, 16), (787, 18))),
        (65, 609, 186, ((632, 18), (701, 18), (760, 18))),
        (58, 643, 142, ((654, 16), (747, 16))),
        (41, 673, 82, ((685, 14), (729, 14))),
    ),
    (
        (78, 555, 225, ((563, 17), (623, 17), (664, 14), (750, 15))),
        (76, 562, 214, ((572, 17), (625, 17), (658, 17), (748, 13))),
        (59, 623, 137, ((630, 17), (704, 13), (723, 18))),
        (23, 0, 0, ((656, 18),)),
    ),
)
STAGE_CLEAR_DELAY = 0.8


def create_space():
    space = pymunk.Space()
    space.gravity = (0, GRAVITY)
    space.iterations = 30
    # 가만히 있는 블록은 잠들게 해서 탑이 저절로 흔들리지 않게 한다.
    space.sleep_time_threshold = 0.4
    space.idle_speed_threshold = 4

    ground = pymunk.Segment(space.static_body, (-2000, GROUND_Y + 5),
                            (WIDTH + 2000, GROUND_Y + 5), 5)
    ground.friction = 1.0
    ground.elasticity = 0.1
    space.add(ground)
    return space, ground


class Block:
    def __init__(self, space, rect):
        self.size = rect.size
        self.start_y = rect.centery
        mass = WOOD_DENSITY * rect.width * rect.height
        self.body = pymunk.Body(mass, pymunk.moment_for_box(mass, rect.size))
        self.body.position = rect.center
        self.shape = pymunk.Poly.create_box(self.body, rect.size)
        self.shape.friction = WOOD_FRICTION
        self.shape.elasticity = WOOD_ELASTICITY
        space.add(self.body, self.shape)

        self.surface = pygame.Surface(rect.size, pygame.SRCALPHA)
        draw_wood(self.surface, self.surface.get_rect())
        self.knocked = False
        self.rest_time = 0.0

    def settled(self, dt, ground):
        if not self.knocked:
            return False

        on_ground = False

        def check_contact(arbiter):
            nonlocal on_ground
            if ground in arbiter.shapes:
                on_ground = True

        self.body.each_arbiter(check_contact)
        if on_ground and self.body.velocity.length < 8 and abs(self.body.angular_velocity) < 0.3:
            self.rest_time += dt
        else:
            self.rest_time = 0.0
        return self.rest_time >= SETTLE_TIME

    def update_knocked(self):
        if self.knocked:
            return False
        tilt = abs(math.remainder(self.body.angle, math.pi))
        dropped = self.body.position.y - self.start_y
        out = not -50 <= self.body.position.x <= WIDTH + 50
        if tilt > KNOCK_ANGLE or dropped > KNOCK_DROP or out:
            self.knocked = True
            return True
        return False

    def draw(self, screen):
        x, y = self.body.position
        surface = pygame.transform.rotate(self.surface, -math.degrees(self.body.angle))
        screen.blit(surface, surface.get_rect(center=(round(x), round(y))))


def build_tower(space, stage_index):
    bottom = GROUND_Y
    blocks = []
    for height, board_left, board_width, posts in STAGES[stage_index]:
        top = bottom - height
        for left, width in posts:
            blocks.append(Block(space, pygame.Rect(left, top, width, height)))
        if board_width:
            blocks.append(Block(space, pygame.Rect(board_left, top - 8, board_width, 8)))
        bottom = top - 8
    return blocks


def remove_blocks(space, blocks):
    for block in blocks:
        space.remove(block.body, block.shape)


def create_ball(space, velocity):
    body = pymunk.Body(BALL_MASS, pymunk.moment_for_circle(BALL_MASS, 0, BALL_RADIUS))
    body.position = (START_X, START_Y)
    body.velocity = velocity
    shape = pymunk.Circle(body, BALL_RADIUS)
    shape.friction = 0.6
    shape.elasticity = 0.35
    space.add(body, shape)
    return body, shape


def draw_wood(screen, rect):
    vertical = rect.height > rect.width
    pygame.draw.rect(screen, (193, 119, 45), rect)
    pygame.draw.rect(screen, (104, 57, 28), rect, 1)
    pygame.draw.line(screen, (248, 186, 91),
                     (rect.left + 1, rect.top + 1),
                     (rect.left + 1, rect.bottom - 2) if vertical
                     else (rect.right - 2, rect.top + 1))
    if vertical:
        for offset in (4, 8):
            x = rect.left + offset
            pygame.draw.line(screen, (159, 91, 35),
                             (x, rect.top + 4), (x, rect.bottom - 5))
        for y in (rect.top + 3, rect.bottom - 4):
            pygame.draw.circle(screen, (113, 63, 31), (rect.centerx, y), 1)


FLEX_ADC_PREFIX = b"# Flex ADC: "


def parse_flex_adc(value):
    adc = int(value)
    return adc if 0 <= adc <= 1023 else None


def parse_sensor_line(line):
    fields = line.decode("utf-8").strip().split(",")
    adc = None
    if ":" in fields[0]:
        labels, values = zip(*(field.split(":", 1) for field in fields))
        if tuple(label.strip() for label in labels) != ("가속도 센서", "휨센서", "버튼 눌림"):
            raise ValueError("Unexpected sensor labels")
        angle, pull, button = values
    else:
        if len(fields) == 4:
            adc = parse_flex_adc(fields.pop())
        pull, angle, button = fields
    return float(pull), float(angle), int(button), adc


def main():
    connection = None
    if INPUT_MODE == "wifi":
        connection = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        connection.setblocking(False)
    elif INPUT_MODE == "serial" and PORT is not None:
        import serial

        connection = serial.Serial(PORT, BAUD_RATE, timeout=0)

    pygame.init()
    screen = pygame.display.set_mode((WIDTH, HEIGHT))
    pygame.display.set_caption("Sensor Slingshot")
    clock = pygame.time.Clock()
    font = pygame.font.Font(None, 32)
    sensor_font = pygame.font.Font(None, 24)
    clear_font = pygame.font.Font(None, 120)

    space, ground = create_space()
    stage_index = 0
    stage_clear_time = 0.0
    blocks = build_tower(space, stage_index)
    score = 0
    pull, angle = DEFAULT_PULL, 40.0
    sensor_angle = angle
    previous_button = 0
    restart_button_down = False
    last_restart_click = None
    serial_buffer = b""
    last_wifi_poll = -WIFI_POLL_MS
    last_sensor_packet = None
    sensor_input = (0.0, 0.0, 0)
    flex_adc = None
    sensor_error = None


    ball = None             # (body, shape)
    ball_time = 0.0
    ball_landed_at = None

    def record_ball_landing(arbiter):
        nonlocal ball_landed_at
        if ground in arbiter.shapes and ball_landed_at is None:
            ball_landed_at = pygame.time.get_ticks()

    accumulator = 0.0
    running = True

    try:
        while running:
            dt = min(clock.tick(60) / 1000, 0.05)
            launch_requested = False
            restart_requested = False
            game_cleared = stage_index + 1 == len(STAGES) and not blocks and ball is None

            for event in pygame.event.get():
                if event.type == pygame.QUIT:
                    running = False
                elif event.type == pygame.KEYDOWN and event.key == pygame.K_SPACE:
                    launch_requested = True

            if connection is None:
                keys = pygame.key.get_pressed()
                pull += (keys[pygame.K_RIGHT] - keys[pygame.K_LEFT]) * 60 * dt
                angle += (keys[pygame.K_UP] - keys[pygame.K_DOWN]) * 60 * dt
                pull = max(0, min(100, pull))
                angle = max(10, min(80, angle))
            else:
                lines = []
                if INPUT_MODE == "wifi":
                    now = pygame.time.get_ticks()
                    if now - last_wifi_poll >= WIFI_POLL_MS:
                        last_wifi_poll = now
                        try:
                            connection.sendto(b"sensor", ESP8266_ENDPOINT)
                        except OSError:
                            pass  # The Wi-Fi interface may still be connecting.
                    for _ in range(16):
                        try:
                            packet, sender = connection.recvfrom(256)
                        except OSError:
                            break
                        if sender == ESP8266_ENDPOINT:
                            lines.append(packet)
                else:
                    # 줄 중간에서 끊겨 들어온 데이터는 다음 프레임까지 보관
                    serial_buffer += connection.read(connection.in_waiting)
                    lines = serial_buffer.split(b"\n")
                    serial_buffer = lines.pop()

                for line in lines:
                    if INPUT_MODE == "serial" and line.startswith(FLEX_ADC_PREFIX):
                        try:
                            flex_adc = parse_flex_adc(line[len(FLEX_ADC_PREFIX):])
                        except ValueError:
                            flex_adc = None
                        continue
                    if line.startswith(b"# MPU-6050"):
                        sensor_error = line.decode("utf-8", errors="replace").lstrip("# ").strip()
                        last_sensor_packet = None
                        flex_adc = None
                        previous_button = 0
                        continue
                    try:
                        new_pull, new_angle, button, packet_adc = parse_sensor_line(line)
                    except ValueError:
                        continue

                    if not (0 <= new_pull <= 100 and 0 <= new_angle <= 180):
                        continue
                    if button not in (0, 1):
                        continue

                    now = pygame.time.get_ticks()
                    if last_sensor_packet is None or now - last_sensor_packet >= 1000:
                        previous_button = 0
                        restart_button_down = False
                        last_restart_click = None
                    last_sensor_packet = now
                    tilt_fraction = (SENSOR_NEUTRAL_DEG - new_angle) / SENSOR_TILT_RANGE_DEG
                    sensor_angle = max(0.0, min(90.0, 45.0 * (1.0 + tilt_fraction)))
                    sensor_input = (new_pull, new_angle, button)
                    if INPUT_MODE == "wifi":
                        flex_adc = packet_adc
                    sensor_error = None
                    if game_cleared:
                        if button and not previous_button:
                            restart_button_down = True
                        elif not button and restart_button_down:
                            restart_button_down = False
                            if last_restart_click is not None and now - last_restart_click <= RESTART_DOUBLE_CLICK_MS:
                                restart_requested = True
                                last_restart_click = None
                            else:
                                last_restart_click = now
                    elif button == 1:
                        pull, angle = new_pull, sensor_angle
                    elif previous_button == 1 and pull >= MIN_PULL:
                        # 버튼을 누르고 있을 때 마지막으로 받은 값으로 발사한다.
                        launch_requested = (pull, angle)
                    previous_button = button

            if restart_requested:
                space, ground = create_space()
                stage_index = 0
                blocks = build_tower(space, stage_index)
                score = 0
                stage_clear_time = 0.0
                accumulator = 0.0
                ball_time = 0.0
                ball_landed_at = None
                pull, angle = sensor_input[0], sensor_angle
                launch_requested = False
                restart_button_down = False
                last_restart_click = None

            standing = [block for block in blocks if not block.knocked]

            if launch_requested and ball is None and standing:
                if launch_requested is True:
                    launch_pull, launch_angle = pull, angle
                else:
                    launch_pull, launch_angle = launch_requested

                if launch_pull >= MIN_PULL:
                    ball = create_ball(space, launch_velocity(launch_pull, launch_angle))
                    ball_time = 0.0
                    ball_landed_at = None

            # 고정 간격으로 물리 시뮬레이션 (블록끼리 부딪히며 연쇄적으로 쓰러진다)
            accumulator += dt
            while accumulator >= PHYSICS_STEP:
                space.step(PHYSICS_STEP)
                if ball is not None and ball_landed_at is None:
                    ball[0].each_arbiter(record_ball_landing)
                accumulator -= PHYSICS_STEP

            for block in blocks:
                if block.update_knocked():
                    score += 100

            gone = [block for block in blocks if block.settled(dt, ground)]
            if gone:
                remove_blocks(space, gone)
                blocks = [block for block in blocks if block not in gone]

            if ball is not None:
                body, shape = ball
                ball_time += dt
                if (
                    ball_landed_at is not None
                    and pygame.time.get_ticks() - ball_landed_at >= BALL_RETURN_MS
                ) or (ball_landed_at is None and ball_time > BALL_MAX_TIME):
                    space.remove(body, shape)
                    ball = None

            standing = [block for block in blocks if not block.knocked]
            if not blocks and ball is None and stage_index + 1 < len(STAGES):
                stage_clear_time += dt
                if stage_clear_time >= STAGE_CLEAR_DELAY:
                    stage_index += 1
                    blocks = build_tower(space, stage_index)
                    stage_clear_time = 0.0

            screen.fill((0, 0, 0))
            pygame.draw.line(screen, (175, 175, 175), (0, GROUND_Y), (WIDTH, GROUND_Y))
            pygame.draw.lines(screen, (205, 205, 205), False,
                              [(START_X - 17, START_Y - 9), (START_X, START_Y + 22),
                               (START_X + 17, START_Y - 9)], 4)
            pygame.draw.line(screen, (205, 205, 205),
                             (START_X, START_Y + 22), (START_X, GROUND_Y), 4)

            for block in blocks:
                block.draw(screen)

            if ball is not None:
                bx, by = ball[0].position
                ball_center = (round(bx), round(by))
            else:
                ball_center = (START_X, START_Y)
                # 미리보기에도 실제 발사와 같은 포물선 식을 사용
                preview_pull, preview_angle = pull, angle
                if connection is not None and previous_button == 0:
                    preview_angle = sensor_angle
                    if preview_pull < MIN_PULL:
                        preview_pull = DEFAULT_PULL
                preview_vx, preview_vy = launch_velocity(preview_pull, preview_angle)
                if standing and preview_pull >= MIN_PULL:
                    for i in range(1, 45):
                        t = i * 0.04
                        px = START_X + preview_vx * t
                        py = START_Y + preview_vy * t + 0.5 * GRAVITY * t**2
                        if (py + BALL_RADIUS >= GROUND_Y or px > WIDTH
                                or any(block.shape.point_query((px, py)).distance <= BALL_RADIUS
                                       for block in blocks)):
                            break
                        pygame.draw.circle(screen, (150, 150, 150),
                                           (round(px), round(py)), 3)

            pygame.draw.circle(screen, (255, 255, 255), ball_center, BALL_RADIUS)

            receiving = (
                connection is not None
                and last_sensor_packet is not None
                and pygame.time.get_ticks() - last_sensor_packet < 1000
            )
            stage_text = font.render(f"Stage {stage_index + 1}/{len(STAGES)}", True, (230, 230, 230))
            stage_rect = stage_text.get_rect(topleft=(20, 20))
            screen.blit(stage_text, stage_rect)

            gauge_title = font.render("Gage", True, (230, 230, 230))
            gauge_title_rect = gauge_title.get_rect(midleft=(stage_rect.right + 12, stage_rect.centery))
            screen.blit(gauge_title, gauge_title_rect)
            gauge = pygame.Rect(gauge_title_rect.right + 8, 0, 180, 22)
            gauge.centery = stage_rect.centery
            pygame.draw.rect(screen, (38, 45, 55), gauge, border_radius=4)
            if receiving:
                flex_percent = sensor_input[0]
                fill = gauge.inflate(-4, -4)
                fill.width = round(fill.width * flex_percent / 100)
                if fill.width:
                    pygame.draw.rect(screen, (95, 205, 145), fill, border_radius=2)
                gauge_label = f"{flex_percent:.0f}%"
            else:
                gauge_label = "--%"
            pygame.draw.rect(screen, (135, 145, 160), gauge, 1, border_radius=4)
            power_text = sensor_font.render(gauge_label, True, (230, 230, 230))
            screen.blit(power_text, power_text.get_rect(midleft=(gauge.right + 8, gauge.centery)))
            score_text = font.render(f"Score {score}", True, (230, 230, 230))
            screen.blit(score_text, score_text.get_rect(midright=(screen.get_width() - 20, stage_rect.centery)))

            aim_angle = sensor_angle if receiving else angle
            aim_status = f"Pull {pull:.0f}%    Angle {aim_angle:.1f} deg"
            hud_bottom = HEIGHT - 6
            if INPUT_MODE != "keyboard":
                adc_value = str(flex_adc) if receiving and flex_adc is not None else "--"
                adc_text = sensor_font.render(f"Flex ADC: {adc_value}", True, (190, 210, 230))
                screen.blit(adc_text, adc_text.get_rect(bottomright=(screen.get_width() - 20, hud_bottom)))
            if connection is not None:
                transport = "Wi-Fi" if INPUT_MODE == "wifi" else PORT
                aim_status += f"    {transport}: {'Receiving' if receiving else 'Waiting'}"
                if receiving:
                    raw_pull, _, button = sensor_input
                    button_state = "DOWN" if button else "UP"
                    input_status = f"Sensor: {raw_pull:.1f}%   {aim_angle:.1f} deg   Button: {button_state}"
                    if button and raw_pull < MIN_PULL:
                        input_status += f"   Bend the sensor to at least {MIN_PULL}%"
                else:
                    input_status = sensor_error or (
                        "Connect to ESP8266-Slingshot in Windows Wi-Fi settings"
                        if INPUT_MODE == "wifi" else "Waiting for ESP8266 sensor data"
                    )
                sensor_text = sensor_font.render(input_status, True, (190, 210, 230))
                sensor_rect = sensor_text.get_rect(bottomleft=(20, hud_bottom))
                screen.blit(sensor_text, sensor_rect)
                hud_bottom = sensor_rect.top - 3
            aim_text = sensor_font.render(aim_status, True, (230, 230, 230))
            screen.blit(aim_text, aim_text.get_rect(bottomleft=(20, hud_bottom)))
            final_stage = stage_index + 1 == len(STAGES)
            if final_stage and not blocks and ball is None:
                center_x, center_y = screen.get_rect().center
                clear_text = clear_font.render("Clear!", True, (255, 255, 255))
                final_score = font.render(f"Score: {score}", True, (230, 230, 230))
                clear_rect = clear_text.get_rect(midbottom=(center_x, center_y - 4))
                score_rect = final_score.get_rect(midtop=(center_x, center_y + 4))
                screen.blit(clear_text, clear_rect)
                screen.blit(final_score, score_rect)
                if connection is not None:
                    restart_hint = sensor_font.render("Press the sensor button twice to restart", True, (230, 230, 230))
                    screen.blit(restart_hint, restart_hint.get_rect(midtop=(center_x, score_rect.bottom + 8)))
            elif not final_stage and not standing:
                screen.blit(font.render("Stage clear!", True, (230, 230, 230)), (20, 52))

            pygame.display.flip()
    finally:
        if connection is not None:
            connection.close()
        pygame.quit()


if __name__ == "__main__":
    main()
